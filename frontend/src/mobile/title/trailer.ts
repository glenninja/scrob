// Scrob Mobile – plays the trailer in the app (TrailerPlayer.astro). The link still goes
// to YouTube, so it works even without scripts.
//
// If the trailer exists as a file on the server it plays in the iPhone's own fullscreen as soon as
// you tap, with sound and from where the studio logos end. The server starts downloading it when the
// title page opens (mobile_trailer_files.fetch_one). If it is not ready yet the page asks for a while
// whether it has become ready, and then preloads it. If you tap before it is ready YouTube plays as before.

import { t } from "../i18n";

const POLL_MS = 3000;
const POLL_MAX_MS = 120_000;

type IosVideo = HTMLVideoElement & { webkitEnterFullscreen?: () => void };

let video: IosVideo | null = null;
let videoId = "";
let poll = 0;

function fileUrl(id: string): string {
  return `/api/proxy/mobile/trailer-files/${encodeURIComponent(id)}.mp4`;
}

function start(link: HTMLElement): number {
  const s = Number(link.dataset.fileStart);
  return Number.isFinite(s) && s > 0 ? s : 0;
}

/** Loads the file in a hidden player, so that fullscreen can be opened directly in the tap. */
function preload(link: HTMLElement): void {
  const id = link.dataset.trailer!;
  if (video && videoId === id && video.isConnected) return;
  video?.remove();
  const v = document.createElement("video") as IosVideo;
  v.playsInline = true;
  v.setAttribute("playsinline", "");
  v.preload = "auto";
  v.disablePictureInPicture = true;
  v.className = "title-trailer-file";
  v.setAttribute("aria-hidden", "true");
  v.tabIndex = -1;
  v.style.cssText = "position:fixed;left:0;bottom:0;width:2px;height:2px;opacity:0;pointer-events:none;";
  v.src = fileUrl(id);
  v.addEventListener("loadedmetadata", () => { v.currentTime = start(link); }, { once: true });
  v.addEventListener("error", () => {
    // The file did not work (removed): YouTube as before.
    delete link.dataset.fileReady;
    v.remove();
    if (video === v) video = null;
  });
  document.body.append(v);
  video = v;
  videoId = id;
}

/** Asks the server whether the trailer has become a file, until it has (or it has taken too long). */
function wait(link: HTMLElement): void {
  clearTimeout(poll);
  const id = link.dataset.trailer!;
  const begin = performance.now();
  const check = async () => {
    if (!link.isConnected || performance.now() - begin > POLL_MAX_MS) return;
    try {
      const r = await fetch(`/api/proxy/mobile/trailer-state/${encodeURIComponent(id)}`, { credentials: "same-origin" });
      const d = (await r.json()) as { ready?: boolean; downloading?: boolean; start?: number | null };
      if (d.ready) {
        link.dataset.fileReady = "1";
        if (d.start) link.dataset.fileStart = String(d.start);
        preload(link);
        return;
      }
      if (!d.downloading) return; // could not be fetched: YouTube
    } catch { /* try again */ }
    poll = window.setTimeout(check, POLL_MS);
  };
  poll = window.setTimeout(check, POLL_MS);
}

function fileInFullscreen(link: HTMLElement): boolean {
  const v = video;
  if (!v || videoId !== link.dataset.trailer || v.readyState < 1 || typeof v.webkitEnterFullscreen !== "function") return false;
  try {
    v.webkitEnterFullscreen();
  } catch {
    return false;
  }
  v.muted = false;
  if (v.ended) v.currentTime = start(link);
  void v.play().catch(() => { /* Safari's controls are there */ });
  v.addEventListener("webkitendfullscreen", () => {
    v.pause();
    v.currentTime = start(link);
  }, { once: true });
  return true;
}

function open(link: HTMLAnchorElement, e: Event): void {
  const dialog = document.querySelector<HTMLDialogElement>("[data-trailer-player]");
  const frame = dialog?.querySelector<HTMLElement>("[data-trailer-frame]");
  const id = link.dataset.trailer;
  if (!dialog || !frame || !id) return;
  const name = link.dataset.trailerName || t("title.trailer.name");
  e.preventDefault();
  if (link.dataset.fileReady && fileInFullscreen(link)) return;
  if (link.dataset.fileReady) {
    // The file, but fullscreen did not work (not loaded yet, or not an iPhone): in the panel.
    const v = document.createElement("video");
    v.controls = true;
    v.playsInline = true;
    v.setAttribute("playsinline", "");
    v.autoplay = true;
    v.src = fileUrl(id);
    v.addEventListener("loadedmetadata", () => { v.currentTime = start(link); }, { once: true });
    frame.replaceChildren(v);
  } else {
    const iframe = document.createElement("iframe");
    const q = new URLSearchParams({ autoplay: "1", playsinline: "1", rel: "0", modestbranding: "1" });
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(id)}?${q}`;
    iframe.title = name;
    iframe.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture";
    iframe.allowFullscreen = true;
    iframe.referrerPolicy = "strict-origin-when-cross-origin";
    frame.replaceChildren(iframe);
  }
  dialog.querySelector("[data-trailer-name]")!.textContent = name;
  dialog.querySelector<HTMLAnchorElement>("[data-trailer-external]")!.href = link.href;
  dialog.showModal();
}

function init(): void {
  const dialog = document.querySelector<HTMLDialogElement>("[data-trailer-player]");
  if (!dialog || dialog.dataset.init) return;
  dialog.dataset.init = "1";
  // The sound should stop when the panel closes.
  dialog.addEventListener("close", () => dialog.querySelector("[data-trailer-frame]")?.replaceChildren());
  // A tap outside the panel closes it.
  dialog.addEventListener("click", (e) => e.target === dialog && dialog.close());
}

document.addEventListener("click", (e) => {
  const link = (e.target as Element).closest?.<HTMLAnchorElement>("a[data-trailer]");
  if (link) open(link, e);
});
document.addEventListener("mobile:title-trailer", (e) => {
  const link = (e as CustomEvent).detail.link as HTMLElement;
  if (link.dataset.fileReady) preload(link);
  else if (link.dataset.fileDownloading) wait(link);
});
document.addEventListener("astro:before-swap", () => {
  clearTimeout(poll);
  video?.pause();
  video = null;
  videoId = "";
});
document.addEventListener("astro:page-load", init);
