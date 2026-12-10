// Scrob Mobile – one shared player for the trailer files in Featured, the stack and fullscreen.
//
// iOS only unmutes a video player that was started or loaded during a tap, and that applies per
// <video>. So there is a single <video> that moves between the cards and switches file: once it
// has received a tap it can play with sound on the next card too, even after a swipe.
// The "sound on/off" choice starts from the setting (data-trailer-sound on the page) and then
// carries over between Featured and the stack during the visit (sessionStorage); if the setting
// changes, it applies again.
//
// The files have been measured on the server (mobile_trailer_files.analyze): data-file-start is
// where the trailer starts after the studio logos, data-file-crop the picture area inside the
// black borders. The player is cropped exactly to that area and fills the frame it is shown in.

import { t } from "../i18n";

const SOUND = "mobile:trailer-sound";

let el: HTMLVideoElement | null = null;
let blessed = false; // has received a tap: allowed to play with sound
let listeners: AbortController | null = null;
let observer: ResizeObserver | null = null;
let cropping: number[] | null = null;

export type TrailerCard = { file: string; start: number; crop: number[] | null };

/** File, start and crop from a card (data-file, data-file-start, data-file-crop). */
export function readCard(k: HTMLElement): TrailerCard | null {
  const file = k.dataset.file;
  if (!file) return null;
  const start = Number(k.dataset.fileStart);
  const crop = (k.dataset.fileCrop ?? "").split(",").map(Number);
  return {
    file,
    start: Number.isFinite(start) && start > 0 ? start : 2,
    crop: crop.length === 6 && crop.every((v) => v >= 0) ? crop : null,
  };
}

function defaultSound(): boolean {
  return document.querySelector<HTMLElement>("[data-trailer-sound]")?.dataset.trailerSound === "1";
}

/** Whether trailers should have sound right now (the choice during the visit, otherwise the setting). */
export function sound(): boolean {
  const v = sessionStorage.getItem(SOUND);
  return v === null ? defaultSound() : v === "1";
}

/** Sound on or off, for all trailers during the visit. */
export function setSound(on: boolean): void {
  sessionStorage.setItem(SOUND, on ? "1" : "0");
  if (el) el.muted = !(on && blessed);
  document.dispatchEvent(new CustomEvent("mobile:trailer-sound", { detail: { on: el ? !el.muted : on } }));
}

/** Shows on a sound button (data-sound) whether the sound is on. */
export function setSoundButton(button: HTMLButtonElement, on: boolean): void {
  button.setAttribute("aria-pressed", String(on));
  button.setAttribute("aria-label", on ? t("explore.sound.off") : t("explore.sound.on"));
}

export function player(): HTMLVideoElement {
  if (el) return el;
  el = document.createElement("video");
  el.muted = true;
  el.playsInline = true;
  el.preload = "auto";
  el.disablePictureInPicture = true;
  el.setAttribute("playsinline", "");
  el.setAttribute("muted", "");
  el.tabIndex = -1;
  el.className = "trailer-file";
  el.controls = false;
  el.removeAttribute("controls");
  return el;
}

// The first tap anywhere on the page unlocks sound for the player. iOS requires the player to be
// called during the tap itself (load, play or muted), and a swipe does not count: hence click.
function bless(): void {
  if (blessed) return;
  const v = player();
  blessed = true;
  if (!v.isConnected || !v.currentSrc) {
    // No file in the player: empty it and reload, that is enough to unlock it.
    v.removeAttribute("src");
    delete v.dataset.file;
    v.load();
    return;
  }
  if (v.paused) {
    // Preloaded but still: start and stop at once (neither seen nor heard).
    v.play().catch(() => { /* interrupted by pause() */ });
    v.pause();
  }
  v.muted = !sound();
  if (!v.paused) document.dispatchEvent(new CustomEvent("mobile:trailer-sound", { detail: { on: !v.muted } }));
}
for (const type of ["click", "keydown"]) document.addEventListener(type, bless, { capture: true, passive: true });

/** Crops the player to the picture area (crop) and lets it fill the frame. */
function layout(frame: HTMLElement): void {
  const v = player();
  const cw = frame.clientWidth;
  const ch = frame.clientHeight;
  if (!cropping || !cw || !ch) {
    v.style.cssText = "";
    frame.classList.remove("cropped");
    return;
  }
  const [x, y, w, h, W, H] = cropping;
  const s = Math.max(cw / w, ch / h);
  // The player is never larger than the frame (k ≤ 1): a <video> much larger than its frame made
  // Safari show its own buttons (−10, pause, +10). The magnification is done with transform instead.
  const k = Math.min(cw / W, ch / H);
  v.style.cssText =
    `position:absolute;object-fit:fill;max-width:none;inset:auto;transform-origin:0 0;` +
    `width:${W * k}px;height:${H * k}px;left:${(cw - w * s) / 2 - x * s}px;top:${(ch - h * s) / 2 - y * s}px;` +
    `transform:scale(${s / k});`;
  frame.classList.add("cropped");
}

export type PlayerEvents = { playing?: () => void; ended?: () => void; error?: () => void };

/** Moves the player into the frame and loads the file (paused). resume: the same file continues where it was. */
export function load(frame: HTMLElement, card: TrailerCard, h: PlayerEvents = {}, resume = false): HTMLVideoElement {
  const v = player();
  listeners?.abort();
  listeners = new AbortController();
  const sig = listeners.signal;
  const same = v.dataset.file === card.file;
  if (v.parentElement !== frame) {
    v.pause();
    frame.replaceChildren(v);
  }
  cropping = card.crop;
  observer?.disconnect();
  observer = new ResizeObserver(() => layout(frame));
  observer.observe(frame);
  layout(frame);
  v.controls = false;
  v.muted = !(sound() && blessed);
  if (!same) {
    v.dataset.file = card.file;
    v.src = card.file;
    v.addEventListener("loadedmetadata", () => { v.currentTime = card.start; }, { once: true, signal: sig });
  } else if (!resume || v.ended) {
    if (v.readyState >= 1) v.currentTime = card.start;
  }
  if (h.playing) v.addEventListener("playing", h.playing, { signal: sig });
  if (h.ended) v.addEventListener("ended", h.ended, { signal: sig });
  if (h.error) v.addEventListener("error", () => { if (v.parentElement === frame) h.error!(); }, { signal: sig });
  return v;
}

/** Plays (with sound if the choice is on and the player is unlocked). If Safari refuses, tries muted. */
export function play(): Promise<void> {
  const v = player();
  v.muted = !(sound() && blessed);
  return v.play().catch(() => {
    v.muted = true;
    return v.play().catch(() => { /* low power mode: the caller cleans up */ });
  });
}

/** Whether the player is in the frame (or anywhere inside the container). */
export function owns(container: Element): boolean {
  return Boolean(el?.parentElement && container.contains(el));
}

/** Stops and removes the player, if it is in the container (otherwise does nothing). */
export function stop(container?: Element): void {
  if (!el || (container && !owns(container))) return;
  listeners?.abort();
  listeners = null;
  observer?.disconnect();
  observer = null;
  el.pause();
  el.controls = false;
  el.parentElement?.classList.remove("cropped");
  el.remove();
}

// ── YouTube ───────────────────────────────────────────────────────────────────
// If the trailer is not available as a file, Featured and the stack play it from YouTube instead.

/** Muted YouTube player without controls that starts by itself at start (seconds). */
export function youtubePlayer(key: string, start: number): HTMLIFrameElement {
  const q = new URLSearchParams({
    // No loop/playlist: then YouTube's mobile player shows previous and next buttons.
    autoplay: "1", mute: "1", controls: "0", playsinline: "1",
    rel: "0", iv_load_policy: "3", disablekb: "1", fs: "0", modestbranding: "1",
    enablejsapi: "1", origin: location.origin, start: String(start),
  });
  const iframe = document.createElement("iframe");
  iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(key)}?${q}`;
  iframe.allow = "autoplay; encrypted-media; picture-in-picture";
  iframe.title = "Trailer";
  iframe.tabIndex = -1;
  iframe.addEventListener("load", () => {
    // Ask the player to report when it is playing (YouTube's postMessage protocol).
    iframe.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*");
  });
  return iframe;
}

/** Sends a command (playVideo, unMute, mute, seekTo …) to a YouTube player. */
export function sendYoutube(iframe: HTMLIFrameElement | null | undefined, func: string, args: unknown[] = []): void {
  iframe?.contentWindow?.postMessage(JSON.stringify({ event: "command", func, args }), "*");
}

// ── Fullscreen ──────────────────────────────────────────────────────────────────
// The iPhone's own fullscreen player (webkitEnterFullscreen) for the player where it sits in the card.
// It must be called during the tap itself and requires the file to have started loading; if that is
// not possible, the dialog below is used.

type IosVideo = HTMLVideoElement & { webkitEnterFullscreen?: () => void };

/** Opens the trailer in the iPhone's own fullscreen, with sound. False if it failed (then nothing is done). */
export function nativeFullscreen(frame: Element, start: number, afterwards: () => void = () => {}): boolean {
  const v = player() as IosVideo;
  if (!owns(frame) || !v.currentSrc || v.readyState < 1 || typeof v.webkitEnterFullscreen !== "function") return false;
  try {
    v.webkitEnterFullscreen();
  } catch {
    return false;
  }
  blessed = true;
  if (v.ended) v.currentTime = start;
  v.muted = false;
  if (v.paused) void v.play().catch(() => { /* Safari's controls are there */ });
  v.addEventListener("webkitendfullscreen", () => {
    // Back in the card: continues where it was, with sound according to the choice.
    v.muted = !sound();
    if (owns(frame) && v.paused && !v.ended) void play();
    afterwards();
  }, { once: true });
  return true;
}

// ── Fullscreen in a dialog (fallback) ──────────────────────────────────────────────────────────────────
// Long press (or the button in Featured) shows the trailer large, with Safari's own controls; the same
// player continues where it was. When it closes, the trailer goes back to the card (afterwards).

let dialog: HTMLDialogElement | null = null;

function createDialog(): HTMLDialogElement {
  if (dialog?.isConnected) return dialog;
  if (!document.getElementById("trailer-fullscreen-style")) {
    const style = document.createElement("style");
    style.id = "trailer-fullscreen-style";
    style.textContent = `
      .trailer-fullscreen { inset: 0; width: 100vw; max-width: 100vw; height: 100dvh; max-height: 100dvh; margin: 0; padding: 0;
        border: 0; background: #000; color: #fff; display: none; flex-direction: column; justify-content: center; }
      .trailer-fullscreen[open] { display: flex; }
      .trailer-fullscreen::backdrop { background: #000; }
      .trailer-fullscreen .th-top { position: absolute; top: 0; left: 0; right: 0; display: flex; align-items: center; gap: 12px;
        padding: calc(env(safe-area-inset-top) + 8px) 16px 8px; z-index: 2; }
      .trailer-fullscreen .th-name { flex: 1; margin: 0; font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .trailer-fullscreen .th-close { width: 44px; height: 44px; border: 0; border-radius: 50%; background: rgba(255,255,255,.14); color: #fff;
        display: grid; place-items: center; }
      .trailer-fullscreen .th-close svg { width: 20px; height: 20px; stroke: currentColor; stroke-width: 2; fill: none; stroke-linecap: round; }
      .trailer-fullscreen .th-frame { width: 100%; aspect-ratio: 16 / 9; max-height: 100dvh; position: relative; }
      .trailer-fullscreen .th-frame video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; background: #000; }
    `;
    document.head.append(style);
  }
  dialog = document.createElement("dialog");
  dialog.className = "trailer-fullscreen";
  dialog.setAttribute("aria-label", "Trailer");
  dialog.innerHTML = `<div class="th-top"><p class="th-name"></p><button type="button" class="th-close" aria-label="${t("explore.trailer.close")}">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div><div class="th-frame"></div>`;
  dialog.querySelector(".th-close")!.addEventListener("click", () => dialog!.close());
  document.body.append(dialog);
  return dialog;
}

/** Shows the trailer large. If it is already playing it continues where it was, otherwise from the start. */
export function fullscreen(card: TrailerCard, name: string, afterwards: () => void): void {
  const d = createDialog();
  d.querySelector(".th-name")!.textContent = name;
  const frame = d.querySelector<HTMLElement>(".th-frame")!;
  const v = load(frame, { ...card, crop: null }, { ended: () => d.close() }, true);
  v.controls = true;
  d.addEventListener("close", () => {
    stop(frame);
    afterwards();
  }, { once: true });
  d.showModal();
  void play();
}
