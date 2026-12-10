// Scrob Mobile – the stack in For You (ForYou.astro). The entry turns into the stack in the same place.
// Swipe (or the buttons): left = Not Interested, up = Request, right = Watchlist.
// Undo takes back the latest one, even a request. The trailer only starts with the Trailer button.
// The player for the top card plays hidden and muted in the background, so that a tap shows it at once
// (iOS only plays with sound after a tap, and a YouTube frame takes several seconds to load).
// If the trailer exists as a file on the server (data-file) it plays in the shared player (trailer.ts)
// without YouTube's controls and title. It is preloaded for the top card and starts on the tap,
// or by itself after AUTO_MS if that is chosen in the settings (data-autoplay). The sound follows
// the choice (trailer.ts). A tap on the trailer shows the card again; a long press on the card shows it
// in fullscreen. Only one trailer plays at a time: while the stack is open Featured stands still
// (mobile:for-you), so the player is only needed here.
// If the file cannot be played, the YouTube player is used instead.
import { navigate } from "astro:transitions/client";
import { undoRequest, requestFromStack } from "../requests";
import { showToast } from "../toast";
import { t } from "../i18n";
import {
  owns, nativeFullscreen, fullscreen, load, readCard, setSound, setSoundButton, sendYoutube, play, player,
  stop as stopFile, youtubePlayer, type TrailerCard,
} from "./trailer";

type Action = "left" | "up" | "right";

const GIVE_UP_MS = 9000;
const NEW_STACK_MS = 1500; // pause after the last card before new suggestions are fetched (time to undo)
const OPEN = "mobile:open-stack";
const WARM_MS = 3000; // how long YouTube's title and logo are shown after start or seeking
const SHOW_CARD_MS = 300; // from tap to picture when the player is already rolling
const LOOP_MS = 15000; // the hidden player seeks back to here, so that you miss at most this much
const SHOW_MS = 2500; // from start to picture when it did not have time to prewarm
const START_S = 2; // the trailer starts here (skips studio logos)
const AUTO_MS = 1500; // autoplay: how long the card is shown before the trailer starts
const LONG_MS = 500; // long press
// A swipe counts when it is long enough (LIMIT_X/LIMIT_Y), or short but fast.
const LIMIT_X = 90;
const LIMIT_Y = 80;
const FAST_PX = 40;
const FAST_SPEED = 0.5; // px per ms
// Where the card goes (dx, dy) when it disappears in that direction, and where it comes back from on Undo.
const OUT: Record<Action, [number, number]> = { right: [520, 0], left: [-520, 0], up: [0, -420] };
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const fraction = (v: number) => Math.max(0, Math.min(1, v));
const genres = (el: HTMLElement) => (el.dataset.genres ?? "").split(",").filter(Boolean).map(Number);

async function call(url: string, init: RequestInit = {}): Promise<void> {
  const res = await fetch(url, { credentials: "same-origin", ...init });
  if (!res.ok) {
    let text = "";
    try { text = (await res.json()).detail ?? ""; } catch { /* nothing */ }
    throw new Error(typeof text === "string" && text ? text : String(res.status));
  }
}

function post(url: string, data: unknown): Promise<void> {
  return call(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
}

/** The file for a card. Without a measured start (data-file-start) it starts at START_S. */
function fileCard(el: HTMLElement): TrailerCard | null {
  const info = readCard(el);
  return info && { ...info, start: el.dataset.fileStart ? info.start : START_S };
}

function init(section: HTMLElement): void {
  const entry = section.querySelector<HTMLButtonElement>("[data-entry]");
  const stack = section.querySelector<HTMLElement>("[data-stack]");
  if (!entry || !stack) return;
  const entryTitle = entry.querySelector<HTMLElement>("[data-entry-title]");
  const surface = stack.querySelector<HTMLElement>("[data-surface]")!;
  const remainingText = stack.querySelector<HTMLElement>("[data-remaining]")!;
  const done = stack.querySelector<HTMLElement>("[data-done]")!;
  const doneText = stack.querySelector<HTMLElement>("[data-done-text]")!;
  const undoButton = stack.querySelector<HTMLButtonElement>("[data-undo]")!;
  const choiceButtons = [...stack.querySelectorAll<HTMLButtonElement>("[data-action]")];
  const total = Number(section.dataset.total) || 0;
  const swipe = section.dataset.controls !== "buttons";
  const autoplay = Boolean(section.dataset.autoplay);
  const remaining: HTMLElement[] = [...surface.querySelectorAll<HTMLElement>("[data-card]")];
  const log: { el: HTMLElement; action: Action }[] = [];
  let busy = false;
  let open = false;
  const end = new AbortController();
  const signal = end.signal;

  // ── How the stack looks ───────────────────────────────────────────────────────
  function render(): void {
    const n = remaining.length;
    remaining.forEach((el, i) => {
      el.hidden = i > 2;
      el.classList.toggle("behind-1", i === 1);
      el.classList.toggle("behind-2", i === 2);
      el.setAttribute("aria-hidden", String(i !== 0));
    });
    done.hidden = n > 0;
    remainingText.textContent = n ? t("explore.forYou.remaining", { count: n, total: Math.max(total, n) }) : "";
    const count = (h: Action) => log.filter((l) => l.action === h).length;
    doneText.textContent = log.length
      ? t("explore.forYou.doneSummary", { watchlist: count("right"), requested: count("up"), skipped: count("left") })
      : t("explore.forYou.fetching");
    undoButton.disabled = !log.length || busy;
    choiceButtons.forEach((b) => (b.disabled = !n || busy));
    if (entryTitle) entryTitle.textContent = t("explore.forYou.newSuggestions", { count: n });
  }

  function place(el: HTMLElement, dx: number, dy: number): void {
    el.style.setProperty("--dx", String(dx));
    el.style.setProperty("--dy", String(dy));
    el.style.setProperty("--right", String(fraction(dx / 80)));
    el.style.setProperty("--left", String(fraction(-dx / 80)));
    el.style.setProperty("--up", String(fraction(-dy / 90 - Math.abs(dx) / 160)));
  }

  function out(el: HTMLElement, h: Action): Promise<void> {
    el.classList.remove("dragging");
    place(el, ...OUT[h]);
    el.style.opacity = "0";
    return new Promise((resolve) => setTimeout(resolve, reducedMotion() ? 0 : 280));
  }

  function back(el: HTMLElement): void {
    el.classList.remove("dragging");
    el.style.opacity = "";
    place(el, 0, 0);
  }

  // ── The trailer ───────────────────────────────────────────────────────────────
  // Prewarming: the player for the top card rolls hidden and muted and seeks back to the start
  // every LOOP_MS. YouTube shows title, logo and controls after start, seeking and pause, so a tap
  // on Trailer does not seek: it only turns on the sound, and the picture is shown once YouTube's
  // controls have disappeared. If prewarming failed (iOS may refuse hidden playback) the tap starts
  // the player and the picture is shown SHOW_MS after it started playing.
  let giveUp = 0;
  let loop = 0;
  let auto = 0;
  let playing = false;
  const lastState = new WeakMap<HTMLElement, number>();
  const warmStart = new WeakMap<HTMLElement, number>();
  const filePlaying = (el: HTMLElement | undefined) => Boolean(el && owns(el));

  function loading(el: HTMLElement, on: boolean): void {
    el.querySelector<HTMLButtonElement>("[data-play]")?.toggleAttribute("data-loading", on);
  }

  /** Removes all players and shows the cards again. */
  function stopTrailer(): void {
    clearTimeout(giveUp);
    clearTimeout(loop);
    clearTimeout(auto);
    playing = false;
    stopFile(surface);
    for (const el of surface.querySelectorAll<HTMLElement>("[data-card]")) {
      el.classList.remove("playing");
      el.querySelector("[data-frame] iframe")?.remove();
      delete el.dataset.ready;
      delete el.dataset.started;
      delete el.dataset.wantsPlay;
      warmStart.delete(el);
      lastState.delete(el);
      loading(el, false);
      const sound = el.querySelector<HTMLButtonElement>("[data-sound]");
      if (sound) setSoundButton(sound, false);
    }
  }

  /** The file in the shared player: loaded and paused until it is started. */
  function loadFile(el: HTMLElement, frame: HTMLElement, resume = false): void {
    load(frame, fileCard(el)!, {
      playing: () => {
        if (remaining[0] !== el || !el.dataset.wantsPlay || el.dataset.started) return;
        // The picture is shown when it actually rolls; no YouTube text to wait out.
        show(el, 120);
        setSoundButton(el.querySelector<HTMLButtonElement>("[data-sound]")!, !player().muted);
      },
      ended: () => {
        if (remaining[0] !== el) return;
        el.dataset.stopped = "1"; // no new autoplay on the same card
        stopTrailer();
        preload();
      },
      error: () => {
        // The file failed (removed or broken): YouTube instead.
        const wanted = Boolean(el.dataset.wantsPlay);
        delete el.dataset.file;
        delete el.dataset.ready;
        stopFile(el);
        createPlayer(el);
        if (wanted) startTrailer(el);
      },
    }, resume);
    el.dataset.ready = "1";
  }

  function createPlayer(el: HTMLElement): void {
    const key = el.dataset.trailer;
    const frame = el.querySelector<HTMLElement>("[data-frame]");
    if (!key || !frame) return;
    if (el.dataset.file) {
      loadFile(el, frame);
      return;
    }
    frame.replaceChildren(youtubePlayer(key, START_S));
  }

  /** Starts the player for the top card, hidden and without sound. */
  function preload(): void {
    const el = remaining[0];
    if (!el || !open || playing || document.hidden || el.querySelector("[data-frame] iframe") || filePlaying(el)) return;
    createPlayer(el);
    // Autoplay (setting): the card is shown for a while first, and a card I stopped does not start again.
    clearTimeout(auto);
    if (autoplay && !el.dataset.stopped && el.dataset.trailer) {
      auto = window.setTimeout(() => {
        if (remaining[0] === el && open && !playing && !busy && !document.hidden) startTrailer(el, true);
      }, AUTO_MS);
    }
  }

  function show(el: HTMLElement, after: number): void {
    clearTimeout(giveUp);
    el.dataset.started = "1";
    giveUp = window.setTimeout(() => {
      if (remaining[0] !== el || !(el.querySelector("[data-frame] iframe") || filePlaying(el))) return;
      loading(el, false);
      el.classList.add("playing");
    }, after);
  }

  function startTrailer(el: HTMLElement, fromAuto = false): void {
    if (!el.dataset.trailer || !open) return;
    document.dispatchEvent(new CustomEvent("mobile:trailer", { detail: { source: "for-you" } }));
    playing = true;
    clearTimeout(auto);
    clearTimeout(loop);
    el.dataset.wantsPlay = "1";
    loading(el, true);
    setSoundButton(el.querySelector<HTMLButtonElement>("[data-sound]")!, true);
    if (el.dataset.file) {
      // Shared player: sound according to the choice (trailer.ts); if Safari refuses it plays muted.
      if (!filePlaying(el)) createPlayer(el);
      void play();
    }
    const iframe = el.querySelector<HTMLIFrameElement>("[data-frame] iframe");
    const began = warmStart.get(el);
    if (iframe && el.dataset.ready && began !== undefined && lastState.get(el) === 1) {
      // Already rolling: just sound on (within the tap), no seeking that brings up YouTube's controls.
      sendYoutube(iframe, "unMute");
      show(el, Math.max(SHOW_CARD_MS, WARM_MS - (performance.now() - began)));
    } else if (iframe && el.dataset.ready) {
      sendYoutube(iframe, "playVideo");
      sendYoutube(iframe, "unMute");
    } else if (!iframe && !el.dataset.file) {
      createPlayer(el);
    }
    if (!el.dataset.started) {
      clearTimeout(giveUp);
      giveUp = window.setTimeout(() => {
        if (el.dataset.started) return;
        if (fromAuto) el.dataset.stopped = "1"; // silent: Safari refused (low power mode)
        stopTrailer();
        preload();
        if (!fromAuto) showToast(t("explore.forYou.trailerFailed"));
      }, GIVE_UP_MS);
    }
  }

  window.addEventListener("message", (e) => {
    if (!/^https:\/\/www\.youtube(-nocookie)?\.com$/.test(e.origin) || typeof e.data !== "string") return;
    let d: { event?: string; info?: { playerState?: number } };
    try { d = JSON.parse(e.data); } catch { return; }
    const el = remaining[0];
    const iframe = el?.querySelector<HTMLIFrameElement>("[data-frame] iframe");
    if (!iframe || e.source !== iframe.contentWindow) return;
    if (!el.dataset.ready) {
      el.dataset.ready = "1";
      // The tap came before the player was ready: start now.
      if (el.dataset.wantsPlay && !el.dataset.started) {
        sendYoutube(iframe, "playVideo");
        sendYoutube(iframe, "unMute");
      }
    }
    if (d.event !== "infoDelivery" || typeof d.info?.playerState !== "number") return;
    const state = d.info.playerState;
    lastState.set(el, state);
    // Ended, or paused during playback (then YouTube shows its controls and suggestions): back to the card.
    if (state === 0 || (state === 2 && el.dataset.started)) {
      stopTrailer();
      preload();
      return;
    }
    if (state !== 1) return;
    if (!el.dataset.wantsPlay) {
      if (!warmStart.has(el)) {
        warmStart.set(el, performance.now());
        // Back to the start at regular intervals while it rolls hidden.
        const round = () => {
          loop = window.setTimeout(() => {
            if (el.dataset.wantsPlay || remaining[0] !== el || !iframe.isConnected) return;
            sendYoutube(iframe, "seekTo", [START_S, true]);
            warmStart.set(el, performance.now());
            round();
          }, LOOP_MS);
        };
        clearTimeout(loop);
        round();
      }
      return;
    }
    if (el.dataset.started) return;
    sendYoutube(iframe, "unMute");
    show(el, SHOW_MS);
  }, { signal });

  // ── The actions ───────────────────────────────────────────────────────────────
  // Phase 3: every swipe is saved as a signal that shapes the next stack. If it fails, nothing shows.
  const SIGNAL: Record<Action, string> = { right: "watchlist", up: "request", left: "not_interested" };
  function sendSignal(el: HTMLElement, h: Action): void {
    void post("/api/proxy/mobile/for-you/signal", {
      type: el.dataset.type, tmdb_id: Number(el.dataset.tmdb), action: SIGNAL[h], title: el.dataset.name ?? "", genres: genres(el),
    }).catch(() => { /* nothing */ });
  }
  function forgetSignal(el: HTMLElement): void {
    void call(`/api/proxy/mobile/for-you/signal?type=${el.dataset.type}&tmdb_id=${el.dataset.tmdb}`, { method: "DELETE" }).catch(() => { /* nothing */ });
  }

  async function perform(h: Action): Promise<void> {
    const el = remaining[0];
    if (!el || busy) return;
    busy = true;
    stopTrailer();
    const type = el.dataset.type!;
    const tmdb = el.dataset.tmdb!;
    const name = el.dataset.name ?? "";
    render();
    try {
      if (h === "up") {
        // The card is lifted while the request is in progress (the panel opens for series) and flies off when it is done.
        place(el, 0, -24);
        if (!(await requestFromStack(type, tmdb, name))) {
          back(el);
          return;
        }
        await out(el, h);
      } else {
        const flight = out(el, h);
        if (h === "right") {
          await post("/api/proxy/mobile/watchlist", { type, tmdb_id: Number(tmdb) });
        } else {
          await post("/api/proxy/mobile/not-interested", { type, tmdb_id: Number(tmdb), genres: genres(el) });
        }
        await flight;
      }
      sendSignal(el, h);
      remaining.shift();
      el.hidden = true;
      el.classList.remove("playing");
      log.push({ el, action: h });
    } catch (e) {
      back(el);
      showToast(t("explore.forYou.failed", { error: (e as Error).message }));
    } finally {
      busy = false;
      render();
      stopTrailer();
      preload();
      if (!remaining.length) scheduleNewStack();
    }
  }

  // Swiped through: the page reloads with a new stack (the backend builds it) that opens straight away.
  let newStack = 0;
  function scheduleNewStack(): void {
    clearTimeout(newStack);
    newStack = window.setTimeout(() => {
      sessionStorage.setItem(OPEN, "1");
      void navigate(location.pathname + location.search, { history: "replace" });
    }, NEW_STACK_MS);
  }

  async function undo(): Promise<void> {
    const last = log[log.length - 1];
    if (!last || busy) return;
    clearTimeout(newStack);
    busy = true;
    render();
    const { el, action } = last;
    const type = el.dataset.type!;
    const tmdb = el.dataset.tmdb!;
    try {
      if (action === "right") {
        await call(`/api/proxy/mobile/watchlist?type=${type}&tmdb_id=${tmdb}`, { method: "DELETE" });
      } else if (action === "left") {
        await call(`/api/proxy/mobile/not-interested?type=${type}&tmdb_id=${tmdb}`, { method: "DELETE" });
      } else if (!(await undoRequest(type, tmdb, el.dataset.name ?? ""))) {
        return;
      }
      log.pop();
      forgetSignal(el);
      stopTrailer();
      remaining.unshift(el);
      // The card comes back from the direction it disappeared in.
      el.classList.add("dragging");
      el.hidden = false;
      el.style.opacity = "0";
      place(el, ...OUT[action]);
      void el.offsetWidth;
      back(el);
    } catch (e) {
      showToast(t("explore.forYou.undoFailed", { error: (e as Error).message }));
    } finally {
      busy = false;
      render();
      stopTrailer();
      preload();
    }
  }

  // ── The swipe ─────────────────────────────────────────────────────────────────
  let start: { x: number; y: number; id: number } | null = null;
  let startTime = 0;
  let moved = false;
  let dx = 0;
  let dy = 0;

  surface.addEventListener("pointerdown", (e) => {
    // A finished swipe usually gives no click on a touch screen; reset so that the next tap goes through.
    moved = false;
    const el = remaining[0];
    if (!swipe || !el || busy || !el.contains(e.target as Node) || (e.target as Element).closest("button")) return;
    start = { x: e.clientX, y: e.clientY, id: e.pointerId };
    startTime = performance.now();
    dx = dy = 0;
    try { el.setPointerCapture(e.pointerId); } catch { /* pointer already released */ }
  }, { signal });
  surface.addEventListener("pointermove", (e) => {
    const el = remaining[0];
    if (!start || !el || e.pointerId !== start.id) return;
    dx = e.clientX - start.x;
    dy = Math.min(20, e.clientY - start.y);
    if (!moved && Math.hypot(dx, dy) > 6) {
      moved = true;
      el.classList.add("dragging");
      if (playing) stopTrailer();
    }
    if (moved) place(el, dx, dy);
  }, { signal });
  const release = (e: PointerEvent) => {
    const el = remaining[0];
    if (!start || !el || e.pointerId !== start.id) return;
    start = null;
    if (!moved) return;
    // Long enough, or short but fast, in the dominant direction.
    const speed = Math.hypot(dx, dy) / Math.max(1, performance.now() - startTime);
    const fast = speed > FAST_SPEED && Math.hypot(dx, dy) > FAST_PX;
    const sideways = Math.abs(dx) >= Math.abs(dy);
    if (sideways && (dx > LIMIT_X || (fast && dx > 0))) void perform("right");
    else if (sideways && (dx < -LIMIT_X || (fast && dx < 0))) void perform("left");
    else if (!sideways && (dy < -LIMIT_Y || (fast && dy < 0))) void perform("up");
    else {
      back(el);
      preload();
    }
  };
  surface.addEventListener("pointerup", release, { signal });
  surface.addEventListener("pointercancel", release, { signal });
  // Otherwise Safari takes over an upward swipe as a page scroll (and cancels the swipe).
  surface.addEventListener("touchmove", (e) => {
    if (start) e.preventDefault();
  }, { passive: false, signal });
  // A swipe should not count as a tap on the link to the title page.
  surface.addEventListener("click", (e) => {
    if (moved) {
      e.preventDefault();
      e.stopPropagation();
      moved = false;
    }
  }, { capture: true, signal });

  // ── Buttons ───────────────────────────────────────────────────────────────────
  entry.addEventListener("click", () => {
    // The stack takes over the trailer: Featured stands still while it is open.
    document.dispatchEvent(new CustomEvent("mobile:for-you", { detail: { active: true } }));
    open = true;
    entry.hidden = true;
    stack.hidden = false;
    render();
    preload();
  }, { signal });
  stack.querySelector("[data-close]")!.addEventListener("click", () => {
    open = false;
    stopTrailer();
    document.dispatchEvent(new CustomEvent("mobile:for-you", { detail: { active: false } }));
    stack.hidden = true;
    entry.hidden = false;
    entry.focus();
  }, { signal });
  undoButton.addEventListener("click", () => void undo(), { signal });
  for (const b of choiceButtons) b.addEventListener("click", () => void perform(b.dataset.action as Action), { signal });
  surface.addEventListener("click", (e) => {
    const t = e.target as Element;
    const el = remaining[0];
    if (!el) return;
    if (t.closest("[data-play]")) {
      e.preventDefault();
      if (!el.dataset.wantsPlay) startTrailer(el);
      player().muted = false; // the Trailer button gives sound (startTrailer otherwise follows the choice)
      return;
    }
    const sound = t.closest<HTMLButtonElement>("[data-sound]");
    if (sound) {
      e.preventDefault();
      const on = sound.getAttribute("aria-pressed") !== "true";
      if (filePlaying(el)) setSound(on); // applies to all trailers during the visit
      else sendYoutube(el.querySelector("iframe"), on ? "unMute" : "mute");
      setSoundButton(sound, on);
      return;
    }
    // Tap on the trailer: back to the card (and no new autoplay on it).
    // The card captures the pointer (the swipe), so the click may land on the card: look at where the tap was.
    const r = el.querySelector("[data-video]")?.getBoundingClientRect();
    const inVideo = t.closest("[data-video]") || (r && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom);
    if (inVideo && el.classList.contains("playing")) {
      e.preventDefault();
      el.dataset.stopped = "1";
      stopTrailer();
      preload();
    }
  }, { signal });

  // Sound changed elsewhere (Featured, or the first tap that unlocked sound).
  document.addEventListener("mobile:trailer-sound", () => {
    const el = remaining[0];
    const button = el?.querySelector<HTMLButtonElement>("[data-sound]");
    if (button && filePlaying(el)) setSoundButton(button, !player().muted);
  }, { signal });

  // ── Long press: the trailer in fullscreen ─────────────────────────────────────
  let longTimer = 0;
  let longPressed = false;
  surface.addEventListener("pointerdown", (e) => {
    longPressed = false;
    const el = remaining[0];
    clearTimeout(longTimer);
    if (!el?.dataset.file || busy || !el.contains(e.target as Node) || (e.target as Element).closest("button")) return;
    const x = e.clientX;
    const y = e.clientY;
    const onMove = (m: PointerEvent) => { if (Math.hypot(m.clientX - x, m.clientY - y) > 8) clearTimeout(longTimer); };
    const press = new AbortController();
    const opts = { signal: AbortSignal.any([signal, press.signal]) };
    const cancel = () => { clearTimeout(longTimer); press.abort(); };
    // Fullscreen must be opened during a tap: when the finger is released after the long press.
    const releaseLong = () => {
      cancel();
      if (longPressed && remaining[0] === el) openFullscreen(el);
    };
    surface.addEventListener("pointermove", onMove, opts);
    surface.addEventListener("touchend", releaseLong, opts);
    surface.addEventListener("pointerup", (u) => { if (u.pointerType !== "touch") releaseLong(); }, opts);
    surface.addEventListener("pointercancel", cancel, opts);
    surface.addEventListener("touchcancel", cancel, opts);
    longTimer = window.setTimeout(() => {
      if (remaining[0] !== el || moved) return;
      longPressed = true;
      start = null; // no swipe from the same press
      back(el);
    }, LONG_MS);
  }, { signal });
  surface.addEventListener("click", (e) => {
    if (!longPressed) return;
    longPressed = false;
    e.preventDefault();
    e.stopPropagation();
  }, { capture: true, signal });

  function openFullscreen(el: HTMLElement): void {
    const info = fileCard(el);
    if (!info) return;
    // The file is already in the card: the iPhone's own fullscreen, and then it continues on the card.
    const frame = el.querySelector<HTMLElement>("[data-frame]");
    if (frame && nativeFullscreen(frame, info.start, () => {
      if (remaining[0] !== el || player().ended) {
        el.dataset.stopped = "1";
        stopTrailer();
        preload();
      }
    })) {
      if (!el.dataset.wantsPlay) startTrailer(el);
      player().muted = false; // fullscreen with sound (startTrailer otherwise follows the choice)
      return;
    }
    const ongoing = el.classList.contains("playing");
    if (!ongoing) stopTrailer();
    clearTimeout(auto);
    clearTimeout(giveUp);
    playing = true;
    fullscreen(info, el.dataset.name ?? "", () => {
      // Back on the card: continues where it was (unless it ended).
      playing = false;
      el.classList.remove("playing");
      delete el.dataset.started;
      if (remaining[0] !== el || !open || player().ended) {
        el.dataset.stopped = "1";
        stopTrailer();
        preload();
        return;
      }
      const frame = el.querySelector<HTMLElement>("[data-frame]")!;
      el.dataset.wantsPlay = "1";
      playing = true;
      loadFile(el, frame, true);
      void play();
    });
  }

  // Only one trailer at a time, and none when the stack is off screen or the app is in the background.
  document.addEventListener("mobile:trailer", (e) => {
    if ((e as CustomEvent).detail?.source !== "for-you" && playing) {
      stopTrailer();
      preload();
    }
  }, { signal });
  const observer = new IntersectionObserver(([hit]) => {
    if (!hit.isIntersecting && playing) {
      stopTrailer();
      preload();
    }
  }, { threshold: 0.6 });
  observer.observe(surface);
  document.addEventListener("visibilitychange", () => (document.hidden ? stopTrailer() : preload()), { signal });
  document.addEventListener("astro:before-swap", () => {
    stopTrailer();
    observer.disconnect();
    end.abort();
  }, { once: true, signal });

  render();
  if (sessionStorage.getItem(OPEN)) {
    sessionStorage.removeItem(OPEN);
    entry.click();
    section.scrollIntoView({ block: "start" });
  }
}

document.addEventListener("astro:page-load", () => {
  const section = document.querySelector<HTMLElement>("[data-for-you]");
  if (section && !section.dataset.init) {
    section.dataset.init = "1";
    init(section);
  }
});
