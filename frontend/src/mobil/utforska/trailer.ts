// Scrob Mobil – en gemensam spelare för trailerfilerna i Utvalt, högen och helskärm.
//
// iOS släpper bara på ljudet i en videospelare som startats eller laddats i ett tryck, och det
// gäller per <video>. Därför finns en enda <video> som flyttas mellan korten och byter fil: när
// den väl fått ett tryck kan den spela med ljud på nästa kort också, även efter ett svep.
// Valet "ljud på/av" börjar från inställningen (data-trailer-ljud på sidan) och följer sedan med
// mellan Utvalt och högen under besöket (sessionStorage); ändras inställningen gäller den igen.
//
// Filerna har mätts på servern (mobil_trailerfil.analysera): data-fil-start är var trailern börjar
// efter bolagsloggorna, data-fil-crop bildytan innanför de svarta kanterna. Spelaren beskärs
// exakt till den ytan och fyller rutan den visas i.

const LJUD = "mobil_trailer_ljud";

let el: HTMLVideoElement | null = null;
let valsignad = false; // har fått ett tryck: får spela med ljud
let lyssnare: AbortController | null = null;
let iakttagare: ResizeObserver | null = null;
let beskarning: number[] | null = null;

export type Kort = { fil: string; start: number; crop: number[] | null };

/** Fil, start och beskärning från ett kort (data-fil, data-fil-start, data-fil-crop). */
export function lasKort(k: HTMLElement): Kort | null {
  const fil = k.dataset.fil;
  if (!fil) return null;
  const start = Number(k.dataset.filStart);
  const crop = (k.dataset.filCrop ?? "").split(",").map(Number);
  return {
    fil,
    start: Number.isFinite(start) && start > 0 ? start : 2,
    crop: crop.length === 6 && crop.every((v) => v >= 0) ? crop : null,
  };
}

function standardLjud(): boolean {
  return document.querySelector<HTMLElement>("[data-trailer-ljud]")?.dataset.trailerLjud === "1";
}

/** Om trailers ska ha ljud just nu (valet under besöket, annars inställningen). */
export function ljud(): boolean {
  const v = sessionStorage.getItem(LJUD);
  return v === null ? standardLjud() : v === "1";
}

/** Ljud på eller av, för alla trailers under besöket. */
export function sattLjud(pa: boolean): void {
  sessionStorage.setItem(LJUD, pa ? "1" : "0");
  if (el) el.muted = !(pa && valsignad);
  document.dispatchEvent(new CustomEvent("mobil:trailerljud", { detail: { pa: el ? !el.muted : pa } }));
}

/** Visar på en ljudknapp (data-ljud) om ljudet är på. */
export function sattLjudknapp(knapp: HTMLButtonElement, pa: boolean): void {
  knapp.setAttribute("aria-pressed", String(pa));
  knapp.setAttribute("aria-label", pa ? "Stäng av ljudet" : "Slå på ljudet");
}

export function spelare(): HTMLVideoElement {
  if (el) return el;
  el = document.createElement("video");
  el.muted = true;
  el.playsInline = true;
  el.preload = "auto";
  el.disablePictureInPicture = true;
  el.setAttribute("playsinline", "");
  el.setAttribute("muted", "");
  el.tabIndex = -1;
  el.className = "trailerfil";
  el.controls = false;
  el.removeAttribute("controls");
  return el;
}

// Första trycket var som helst på sidan låser upp ljudet för spelaren. iOS kräver att spelaren
// anropas i själva trycket (load, play eller muted), och ett svep räknas inte: därför click.
function valsigna(): void {
  if (valsignad) return;
  const v = spelare();
  valsignad = true;
  if (!v.isConnected || !v.currentSrc) {
    // Ingen fil i spelaren: töm den och ladda om, det räcker som upplåsning.
    v.removeAttribute("src");
    delete v.dataset.fil;
    v.load();
    return;
  }
  if (v.paused) {
    // Förladdad men stilla: starta och stoppa direkt (syns och hörs inte).
    v.play().catch(() => { /* avbrutet av pause() */ });
    v.pause();
  }
  v.muted = !ljud();
  if (!v.paused) document.dispatchEvent(new CustomEvent("mobil:trailerljud", { detail: { pa: !v.muted } }));
}
for (const typ of ["click", "keydown"]) document.addEventListener(typ, valsigna, { capture: true, passive: true });

/** Beskär spelaren till bildytan (crop) och låter den fylla rutan. */
function lagg(ruta: HTMLElement): void {
  const v = spelare();
  const cw = ruta.clientWidth;
  const ch = ruta.clientHeight;
  if (!beskarning || !cw || !ch) {
    v.style.cssText = "";
    ruta.classList.remove("beskuren");
    return;
  }
  const [x, y, w, h, W, H] = beskarning;
  const s = Math.max(cw / w, ch / h);
  // Spelaren är aldrig större än rutan (k ≤ 1): en <video> som är mycket större än sin ruta fick
  // Safari att visa sina egna knappar (−10, paus, +10). Förstoringen görs i stället med transform.
  const k = Math.min(cw / W, ch / H);
  v.style.cssText =
    `position:absolute;object-fit:fill;max-width:none;inset:auto;transform-origin:0 0;` +
    `width:${W * k}px;height:${H * k}px;left:${(cw - w * s) / 2 - x * s}px;top:${(ch - h * s) / 2 - y * s}px;` +
    `transform:scale(${s / k});`;
  ruta.classList.add("beskuren");
}

export type Handelser = { playing?: () => void; ended?: () => void; error?: () => void };

/** Flyttar spelaren till rutan och laddar filen (står still). fortsatt: samma fil fortsätter där den var. */
export function laddaIn(ruta: HTMLElement, kort: Kort, h: Handelser = {}, fortsatt = false): HTMLVideoElement {
  const v = spelare();
  lyssnare?.abort();
  lyssnare = new AbortController();
  const sig = lyssnare.signal;
  const samma = v.dataset.fil === kort.fil;
  if (v.parentElement !== ruta) {
    v.pause();
    ruta.replaceChildren(v);
  }
  beskarning = kort.crop;
  iakttagare?.disconnect();
  iakttagare = new ResizeObserver(() => lagg(ruta));
  iakttagare.observe(ruta);
  lagg(ruta);
  v.controls = false;
  v.muted = !(ljud() && valsignad);
  if (!samma) {
    v.dataset.fil = kort.fil;
    v.src = kort.fil;
    v.addEventListener("loadedmetadata", () => { v.currentTime = kort.start; }, { once: true, signal: sig });
  } else if (!fortsatt || v.ended) {
    if (v.readyState >= 1) v.currentTime = kort.start;
  }
  if (h.playing) v.addEventListener("playing", h.playing, { signal: sig });
  if (h.ended) v.addEventListener("ended", h.ended, { signal: sig });
  if (h.error) v.addEventListener("error", () => { if (v.parentElement === ruta) h.error!(); }, { signal: sig });
  return v;
}

/** Spelar (med ljud om valet är på och spelaren låsts upp). Vägrar Safari försöks utan ljud. */
export function spela(): Promise<void> {
  const v = spelare();
  v.muted = !(ljud() && valsignad);
  return v.play().catch(() => {
    v.muted = true;
    return v.play().catch(() => { /* strömsparläge: den som anropar städar */ });
  });
}

/** Om spelaren ligger i rutan (eller någonstans inuti behållaren). */
export function ager(behallare: Element): boolean {
  return Boolean(el?.parentElement && behallare.contains(el));
}

/** Stoppar och tar bort spelaren, om den ligger i behållaren (annars görs inget). */
export function stoppa(behallare?: Element): void {
  if (!el || (behallare && !ager(behallare))) return;
  lyssnare?.abort();
  lyssnare = null;
  iakttagare?.disconnect();
  iakttagare = null;
  el.pause();
  el.controls = false;
  el.parentElement?.classList.remove("beskuren");
  el.remove();
}

// ── YouTube ───────────────────────────────────────────────────────────────────
// Finns trailern inte som fil spelar Utvalt och högen den från YouTube i stället.

/** Ljudlös YouTube-spelare utan knappar som startar själv vid start (sekunder). */
export function youtubeSpelare(nyckel: string, start: number): HTMLIFrameElement {
  const q = new URLSearchParams({
    // Ingen loop/playlist: då visar YouTubes mobilspelare knappar för föregående och nästa.
    autoplay: "1", mute: "1", controls: "0", playsinline: "1",
    rel: "0", iv_load_policy: "3", disablekb: "1", fs: "0", modestbranding: "1",
    enablejsapi: "1", origin: location.origin, start: String(start),
  });
  const iframe = document.createElement("iframe");
  iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(nyckel)}?${q}`;
  iframe.allow = "autoplay; encrypted-media; picture-in-picture";
  iframe.title = "Trailer";
  iframe.tabIndex = -1;
  iframe.addEventListener("load", () => {
    // Be spelaren berätta när den spelar (YouTubes postMessage-protokoll).
    iframe.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*");
  });
  return iframe;
}

/** Skickar ett kommando (playVideo, unMute, mute, seekTo …) till en YouTube-spelare. */
export function skickaYoutube(iframe: HTMLIFrameElement | null | undefined, func: string, args: unknown[] = []): void {
  iframe?.contentWindow?.postMessage(JSON.stringify({ event: "command", func, args }), "*");
}

// ── Helskärm ──────────────────────────────────────────────────────────────────
// iPhones egen helskärmsspelare (webkitEnterFullscreen) för spelaren där den ligger i kortet. Den
// måste anropas i själva trycket och kräver att filen börjat laddas; går det inte används dialogen nedan.

type IosVideo = HTMLVideoElement & { webkitEnterFullscreen?: () => void };

/** Öppnar trailern i iPhones egen helskärm, med ljud. Falskt om det inte gick (då görs inget). */
export function inbyggdHelskarm(ruta: Element, start: number, efterAt: () => void = () => {}): boolean {
  const v = spelare() as IosVideo;
  if (!ager(ruta) || !v.currentSrc || v.readyState < 1 || typeof v.webkitEnterFullscreen !== "function") return false;
  try {
    v.webkitEnterFullscreen();
  } catch {
    return false;
  }
  valsignad = true;
  if (v.ended) v.currentTime = start;
  v.muted = false;
  if (v.paused) void v.play().catch(() => { /* Safaris knappar finns */ });
  v.addEventListener("webkitendfullscreen", () => {
    // Tillbaka i kortet: fortsätter där den var, med ljud enligt valet.
    v.muted = !ljud();
    if (ager(ruta) && v.paused && !v.ended) void spela();
    efterAt();
  }, { once: true });
  return true;
}

// ── Helskärm i en dialog (reserv) ──────────────────────────────────────────────────────────────────
// Långtryck (eller knappen i Utvalt) visar trailern stort, med Safaris egna knappar; samma spelare
// fortsätter där den var. Stängs den går trailern tillbaka till kortet (efterAt).

let dialog: HTMLDialogElement | null = null;

function skapaDialog(): HTMLDialogElement {
  if (dialog?.isConnected) return dialog;
  if (!document.getElementById("trailer-helskarm-stil")) {
    const stil = document.createElement("style");
    stil.id = "trailer-helskarm-stil";
    stil.textContent = `
      .trailer-helskarm { inset: 0; width: 100vw; max-width: 100vw; height: 100dvh; max-height: 100dvh; margin: 0; padding: 0;
        border: 0; background: #000; color: #fff; display: none; flex-direction: column; justify-content: center; }
      .trailer-helskarm[open] { display: flex; }
      .trailer-helskarm::backdrop { background: #000; }
      .trailer-helskarm .th-topp { position: absolute; top: 0; left: 0; right: 0; display: flex; align-items: center; gap: 12px;
        padding: calc(env(safe-area-inset-top) + 8px) 16px 8px; z-index: 2; }
      .trailer-helskarm .th-namn { flex: 1; margin: 0; font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .trailer-helskarm .th-stang { width: 44px; height: 44px; border: 0; border-radius: 50%; background: rgba(255,255,255,.14); color: #fff;
        display: grid; place-items: center; }
      .trailer-helskarm .th-stang svg { width: 20px; height: 20px; stroke: currentColor; stroke-width: 2; fill: none; stroke-linecap: round; }
      .trailer-helskarm .th-ruta { width: 100%; aspect-ratio: 16 / 9; max-height: 100dvh; position: relative; }
      .trailer-helskarm .th-ruta video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; background: #000; }
    `;
    document.head.append(stil);
  }
  dialog = document.createElement("dialog");
  dialog.className = "trailer-helskarm";
  dialog.setAttribute("aria-label", "Trailer");
  dialog.innerHTML = `<div class="th-topp"><p class="th-namn"></p><button type="button" class="th-stang" aria-label="Stäng trailern">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div><div class="th-ruta"></div>`;
  dialog.querySelector(".th-stang")!.addEventListener("click", () => dialog!.close());
  document.body.append(dialog);
  return dialog;
}

/** Visar trailern stort. Spelar den redan fortsätter den där den var, annars från början. */
export function helskarm(kort: Kort, namn: string, efterAt: () => void): void {
  const d = skapaDialog();
  d.querySelector(".th-namn")!.textContent = namn;
  const ruta = d.querySelector<HTMLElement>(".th-ruta")!;
  const v = laddaIn(ruta, { ...kort, crop: null }, { ended: () => d.close() }, true);
  v.controls = true;
  d.addEventListener("close", () => {
    stoppa(ruta);
    efterAt();
  }, { once: true });
  d.showModal();
  void spela();
}
