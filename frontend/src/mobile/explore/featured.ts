// Scrob Mobile – Featured in Explore (Featured.astro): which card is shown, the page's
// colors and the muted trailer that fades in when you stop on a card.
// The YouTube player takes several seconds to load on the phone. So it is loaded hidden almost
// immediately when the card has stopped, and fades in when it plays, but no earlier than SHOW_MS
// after the card stopped (so that a quick swipe does not flash a trailer).
// If the trailer exists as a file on the server (data-file) it plays in the shared player (trailer.ts),
// without YouTube's controls and title: it is loaded immediately when the card has stopped and starts
// playing once the poster has been shown for exactly SHOW_FILE_MS. If the file cannot be played,
// YouTube is used instead.
// Long press on a card with a trailer (or the button) shows the trailer in fullscreen.
import {
  owns, fullscreen, nativeFullscreen, load, readCard, setSound, setSoundButton, sendYoutube, play, player,
  stop as stopFile, youtubePlayer,
} from "./trailer";

const WAIT_MS = 300;
const SHOW_FILE_MS = 1500;
const COLOR_MS = 2500; // how often the background colors are taken from the trailer
const SHOW_MS = 2500;
const GIVE_UP_MS = 9000; // if it does not play within this time (for example low power mode) it is removed
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function initFeatured(section: HTMLElement): void {
  const track = section.querySelector<HTMLElement>("[data-featured]")!;
  const cards = [...track.querySelectorAll<HTMLElement>(".card")];
  const bars = [...section.querySelectorAll<HTMLElement>("[data-bars] span")];
  const ambient = [...section.querySelectorAll<HTMLElement>("[data-ambient]")];
  const ambientRoot = section.querySelector<HTMLElement>(".ambient");
  const canvases = [...section.querySelectorAll<HTMLCanvasElement>("[data-ambient-video]")];
  const theater = section.querySelector<HTMLDialogElement>("[data-theater]")!;
  let active = 0;
  let timer = 0;
  let giveUp = 0;
  let showTimer = 0;
  let stoppedAt = 0; // when the card stopped (performance.now)
  let visible = true;
  let forYouOpen = false; // the stack in For You is open: it has the trailer (forYou.ts)
  const end = new AbortController();
  const signal = end.signal;

  // ── Colors from the trailer ────────────────────────────────────────────────────
  // While the file plays, a small image of it (inside the black borders) is drawn every
  // COLOR_MS. Two canvases take turns and cross-fade, so the colors glide.
  let colorTimer = 0;
  let canvasIndex = 0;
  function colorStart(info: { crop: number[] | null }): void {
    colorStop();
    if (!ambientRoot || canvases.length < 2) return;
    const grab = () => {
      const v = player();
      if (v.paused || v.readyState < 2 || !v.videoWidth) return;
      const c = canvases[canvasIndex ^ 1];
      const g = c.getContext("2d");
      if (!g) return;
      try {
        if (info.crop) {
          const [x, y, w, h, W] = info.crop;
          const f = v.videoWidth / W;
          g.drawImage(v, x * f, y * f, w * f, h * f, 0, 0, c.width, c.height);
        } else {
          g.drawImage(v, 0, 0, c.width, c.height);
        }
      } catch {
        return;
      }
      canvasIndex ^= 1;
      canvases.forEach((d, i) => d.classList.toggle("on", i === canvasIndex));
      ambientRoot.classList.add("has-video");
    };
    grab();
    colorTimer = window.setInterval(grab, COLOR_MS);
  }
  function colorStop(): void {
    clearInterval(colorTimer);
    ambientRoot?.classList.remove("has-video");
    canvases.forEach((d) => d.classList.remove("on"));
  }

  function stopTrailer(): void {
    colorStop();
    clearTimeout(timer);
    clearTimeout(giveUp);
    clearTimeout(showTimer);
    for (const k of cards) {
      const v = k.querySelector<HTMLElement>("[data-video]");
      if (v?.firstChild) {
        v.classList.remove("playing");
        const frame = v.firstElementChild;
        if (frame && owns(frame)) player().pause();
        // The image fades out before the player is removed (if it has moved to another card, nothing is done).
        setTimeout(() => {
          if (!frame) return;
          stopFile(frame);
          frame.remove();
        }, 500);
      }
      const soundButton = k.querySelector<HTMLButtonElement>("[data-sound]");
      if (soundButton) {
        soundButton.hidden = true;
        setSoundButton(soundButton, false);
      }
    }
  }

  function startTrailer(k: HTMLElement): void {
    const key = k.dataset.trailer;
    const v = k.querySelector<HTMLElement>("[data-video]");
    if (!key || !v || reducedMotion() || !visible || document.hidden || theater.open || forYouOpen) return;
    document.dispatchEvent(new CustomEvent("mobile:trailer", { detail: { source: "featured" } }));
    if (k.dataset.file) {
      startFile(k, v);
      return;
    }
    // The trailer is shown in a square (less cropped than the whole portrait card).
    const frame = document.createElement("div");
    frame.className = "trailer-frame";
    frame.append(youtubePlayer(key, 4));
    delete v.dataset.started;
    v.replaceChildren(frame);
    giveUp = window.setTimeout(() => {
      if (!v.classList.contains("playing")) stopTrailer();
    }, GIVE_UP_MS);
  }

  let resume = false; // after fullscreen: the same trailer continues where it was

  /** The trailer as a file in the shared player: loaded immediately, plays once the poster has been shown SHOW_FILE_MS. */
  function startFile(k: HTMLElement, v: HTMLElement): void {
    const info = readCard(k)!;
    const frame = document.createElement("div");
    frame.className = "trailer-frame";
    delete v.dataset.started;
    v.replaceChildren(frame);
    const again = resume;
    resume = false;
    load(frame, info, {
      playing: () => {
        if (v.dataset.started) return;
        v.dataset.started = "1";
        clearTimeout(giveUp);
        v.classList.add("playing");
        const button = k.querySelector<HTMLButtonElement>("[data-sound]")!;
        button.hidden = false;
        setSoundButton(button, !player().muted);
        colorStart(info);
      },
      ended: () => stopTrailer(),
      error: () => {
        // The file failed: YouTube instead.
        delete k.dataset.file;
        stopTrailer();
        startTrailer(k);
      },
    }, again);
    showTimer = window.setTimeout(() => {
      if (owns(frame)) void play();
    }, again ? 0 : Math.max(0, stoppedAt + SHOW_FILE_MS - performance.now()));
    giveUp = window.setTimeout(() => {
      if (!v.classList.contains("playing")) stopTrailer();
    }, SHOW_FILE_MS + GIVE_UP_MS);
  }

  function select(i: number): void {
    if (i === active) return;
    active = i;
    cards.forEach((k, j) => k.classList.toggle("active", j === i));
    bars.forEach((s, j) => s.classList.toggle("on", j === i));
    ambient.forEach((a) => a.classList.toggle("on", Number(a.dataset.ambient) === i));
  }

  function schedule(): void {
    stopTrailer();
    stoppedAt = performance.now();
    // A file is loaded immediately (it is only shown after SHOW_FILE_MS anyway); YouTube waits a little.
    timer = window.setTimeout(() => startTrailer(cards[active]), cards[active]?.dataset.file ? 0 : WAIT_MS);
  }

  // The swipe: as little as possible is done during the swipe (the trailer just fades out), and once it
  // has stopped we make sure a card is centered. Safari sometimes stopped between two cards.
  let frameRequest = 0;
  let still = 0;
  let swiping = false;
  let finger = false;
  const step = () => (cards.length > 1 ? cards[1].offsetLeft - cards[0].offsetLeft : track.clientWidth);
  const nearest = () => Math.min(Math.max(Math.round(track.scrollLeft / step()), 0), cards.length - 1);
  function waitForStill(): void {
    clearTimeout(still);
    still = window.setTimeout(settle, 160);
  }
  track.addEventListener("touchstart", () => { finger = true; }, { passive: true });
  track.addEventListener("touchend", () => {
    finger = false;
    waitForStill();
  }, { passive: true });
  track.addEventListener("touchcancel", () => { finger = false; }, { passive: true });

  function settle(): void {
    // A tap without a swipe (for example on the sound button) should not restart the trailer.
    if (finger || !swiping) return;
    const i = nearest();
    const target = i * step();
    if (Math.abs(track.scrollLeft - target) > 2) {
      track.scrollTo({ left: target, behavior: reducedMotion() ? "auto" : "smooth" });
      return; // the scroll events from scrollTo lead back here
    }
    swiping = false;
    select(i);
    schedule();
  }

  track.addEventListener("scroll", () => {
    if (!swiping) {
      swiping = true;
      clearTimeout(timer);
      clearTimeout(giveUp);
      clearTimeout(showTimer);
      for (const v of section.querySelectorAll<HTMLElement>("[data-video].playing")) v.classList.remove("playing");
    }
    cancelAnimationFrame(frameRequest);
    frameRequest = requestAnimationFrame(() => select(nearest()));
    waitForStill();
  }, { passive: true });

  // Messages from the YouTube player: fade in when it plays, show the sound button.
  window.addEventListener("message", (e) => {
    if (!/^https:\/\/www\.youtube(-nocookie)?\.com$/.test(e.origin) || typeof e.data !== "string") return;
    let d: { event?: string; info?: { playerState?: number } };
    try { d = JSON.parse(e.data); } catch { return; }
    const iframe = cards[active]?.querySelector("iframe");
    if (!iframe || e.source !== iframe.contentWindow) return;
    if (d.event !== "infoDelivery" || typeof d.info?.playerState !== "number") return;
    const v = iframe.closest<HTMLElement>("[data-video]")!;
    const state = d.info.playerState;
    if (state === 0) {
      // The trailer has ended: fade back to the poster.
      stopTrailer();
      return;
    }
    if (state !== 1 || v.dataset.started) return;
    v.dataset.started = "1";
    clearTimeout(giveUp);
    const k = cards[active];
    showTimer = window.setTimeout(() => {
      if (!iframe.isConnected) return;
      v.classList.add("playing");
      k.querySelector<HTMLElement>("[data-sound]")!.hidden = false;
    }, Math.max(0, stoppedAt + SHOW_MS - performance.now()));
  }, { signal });

  // The trailer in fullscreen: the button next to the speaker or a long press on the card.
  function openTheater(k: HTMLElement, withSound: boolean): void {
    const key = k.dataset.trailer;
    if (!key) return;
    // The file is already in the card: the iPhone's own fullscreen straight away, and then it continues on the card.
    const info = readCard(k);
    const frame = k.querySelector(".trailer-frame");
    if (info && frame && nativeFullscreen(frame, info.start, () => {
      if (player().ended) stopTrailer();
    })) return;
    stopTrailer();
    clearTimeout(still);
    const name = k.querySelector("h2")?.textContent?.trim() || k.querySelector<HTMLImageElement>(".logo")?.alt || "";
    theater.querySelector("[data-theater-name]")!.textContent = name;
    if (info) {
      // The same player, large and with Safari's own controls; continues where it was. When it closes
      // the trailer continues on the card.
      fullscreen(info, name, () => {
        // Ended in fullscreen: the poster; otherwise the trailer continues on the card.
        resume = !player().ended;
        schedule();
      });
      return;
    }
    const q = new URLSearchParams({
      autoplay: "1", mute: withSound ? "0" : "1", controls: "1", playsinline: "1", rel: "0",
      modestbranding: "1", iv_load_policy: "3", enablejsapi: "1", origin: location.origin,
    });
    const iframe = document.createElement("iframe");
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(key)}?${q}`;
    iframe.title = "Trailer";
    iframe.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture";
    iframe.allowFullscreen = true;
    theater.querySelector("[data-theater-frame]")!.replaceChildren(iframe);
    theater.showModal();
  }
  theater.addEventListener("close", () => {
    theater.querySelector("[data-theater-frame]")!.replaceChildren();
    schedule();
  }, { signal });
  document.addEventListener("mobile:long-press", (e) => {
    // Long press on a card with a trailer shows the trailer in fullscreen (instead of the quick menu).
    const k = ((e as CustomEvent).detail.el as HTMLElement).closest<HTMLElement>(".card[data-trailer]");
    if (!k || !track.contains(k)) return;
    e.preventDefault();
    // Fullscreen must be opened during a tap: when the finger is released.
    const press = new AbortController();
    const release = () => {
      press.abort();
      openTheater(k, false);
    };
    const opts = { capture: true, signal: AbortSignal.any([signal, press.signal]) };
    document.addEventListener("touchend", release, opts);
    document.addEventListener("pointerup", (u) => { if (u.pointerType !== "touch") release(); }, opts);
    for (const t of ["touchcancel", "pointercancel"]) document.addEventListener(t, () => press.abort(), opts);
  }, { signal });

  track.addEventListener("click", (e) => {
    const t = e.target as Element;
    // The shared transition to the title page is only set when you tap the card.
    // With a fixed name the image was drawn on top of everything at full size when coming from
    // another tab (the page then has no matching element), and it looked like a flicker.
    const link = t.closest<HTMLAnchorElement>("a[href]");
    const vt = link?.closest(".card")?.querySelector<HTMLElement>("[data-vt]");
    if (vt) vt.style.setProperty("view-transition-name", vt.dataset.vt!);
    const fullscreenButton = t.closest<HTMLElement>("[data-fullscreen]");
    if (fullscreenButton) {
      e.preventDefault();
      e.stopPropagation();
      openTheater(fullscreenButton.closest<HTMLElement>(".card")!, true);
      return;
    }
    const button = t.closest<HTMLButtonElement>("[data-sound]");
    if (!button) return;
    e.preventDefault();
    e.stopPropagation();
    const on = button.getAttribute("aria-pressed") !== "true";
    const k = button.closest<HTMLElement>(".card");
    if (k?.dataset.file) {
      // The choice applies to all trailers during the visit (also in the stack).
      setSound(on);
    } else {
      sendYoutube(k?.querySelector("iframe"), on ? "unMute" : "mute");
    }
    setSoundButton(button, on);
  }, true);

  // Sound changed elsewhere (the stack, or the first tap that unlocked sound).
  document.addEventListener("mobile:trailer-sound", () => {
    const k = cards[active];
    const button = k?.querySelector<HTMLButtonElement>("[data-sound]");
    if (button && k.dataset.file && owns(k)) setSoundButton(button, !player().muted);
  }, { signal });

  // Only one trailer at a time: the stack in For You takes over when it opens.
  document.addEventListener("mobile:for-you", (e) => {
    forYouOpen = Boolean((e as CustomEvent).detail?.active);
    if (forYouOpen) stopTrailer(); else schedule();
  }, { signal });
  document.addEventListener("mobile:trailer", (e) => {
    if ((e as CustomEvent).detail?.source !== "featured") stopTrailer();
  }, { signal });

  // No trailer when the card is off screen or the app is in the background.
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible) schedule(); else stopTrailer();
  }, { threshold: 0.6 });
  observer.observe(track);
  document.addEventListener("visibilitychange", () => (document.hidden ? stopTrailer() : schedule()), { signal });
  // On page change: stop the trailer and release the listeners on window and document.
  document.addEventListener("astro:before-swap", () => {
    stopTrailer();
    observer.disconnect();
    end.abort();
  }, { once: true, signal });
}

// The logo: if it cannot be loaded the title is shown as text, and if it is dark it gets a light
// glow (the image comes through our own proxy, so it can be read in a canvas).
function checkLogo(img: HTMLImageElement): void {
  const fallback = () => {
    // First the original (for SVG logos that were fetched as PNG), then the title as text.
    const other = img.dataset.fallback;
    if (other) {
      delete img.dataset.fallback;
      img.addEventListener("error", fallback, { once: true });
      img.addEventListener("load", measure, { once: true });
      img.src = other;
      return;
    }
    img.closest("a")?.querySelector<HTMLElement>(".title-text")?.removeAttribute("hidden");
    img.closest("h2")?.classList.remove("has-logo");
    img.remove();
  };
  const measure = () => {
    if (!img.naturalWidth) return fallback();
    try {
      const b = 48;
      const h = Math.max(1, Math.round((b * img.naturalHeight) / img.naturalWidth));
      const c = document.createElement("canvas");
      c.width = b;
      c.height = h;
      const ctx = c.getContext("2d", { willReadFrequently: true })!;
      ctx.drawImage(img, 0, 0, b, h);
      const px = ctx.getImageData(0, 0, b, h).data;
      let sum = 0;
      let count = 0;
      for (let i = 0; i < px.length; i += 4) {
        if (px[i + 3] < 128) continue;
        sum += 0.2126 * px[i] + 0.7152 * px[i + 1] + 0.0722 * px[i + 2];
        count++;
      }
      // Almost empty (TMDB's PNG copy of an SVG is sometimes transparent): show the title as text.
      // The SVG original is skipped, because what could not be drawn as PNG rarely shows in Safari.
      if (count < (px.length / 4) * 0.02) {
        delete img.dataset.fallback;
        return fallback();
      }
      // Dark: give it a light glow.
      if (sum / count / 255 < 0.3) img.classList.add("dark");
    } catch {
      // The image could not be read (Safari and SVG): give it the glow to be safe.
      img.classList.add("dark");
    }
  };
  img.addEventListener("error", fallback, { once: true });
  if (img.complete) measure(); else img.addEventListener("load", measure, { once: true });
}

document.addEventListener("astro:page-load", () => {
  for (const img of document.querySelectorAll<HTMLImageElement>("[data-featured-section] img[data-logo]")) checkLogo(img);
  const section = document.querySelector<HTMLElement>("[data-featured-section]");
  if (section && !section.dataset.init) {
    section.dataset.init = "1";
    initFeatured(section);
  }
});
