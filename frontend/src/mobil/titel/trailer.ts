// Scrob Mobil – spelar trailern i appen (TrailerSpelare.astro). Länken går
// fortfarande till YouTube, så den fungerar även utan skript.
//
// Finns trailern som fil på servern spelas den i iPhones egen helskärm direkt när man trycker,
// med ljud och från där bolagsloggorna slutat. Servern börjar ladda ner den när titelsidan
// öppnas (mobil_trailerfil.hamta_en). Är den inte klar än frågar sidan en stund om den blivit
// det, och förladdar den då. Trycker man innan den är klar spelas YouTube som förut.

const FRAGA_MS = 3000;
const FRAGA_MAX_MS = 120_000;

type IosVideo = HTMLVideoElement & { webkitEnterFullscreen?: () => void };

let film: IosVideo | null = null;
let filmId = "";
let fraga = 0;

function filAdress(id: string): string {
  return `/api/proxy/mobil/trailerfil/${encodeURIComponent(id)}.mp4`;
}

function start(lank: HTMLElement): number {
  const s = Number(lank.dataset.filStart);
  return Number.isFinite(s) && s > 0 ? s : 0;
}

/** Laddar filen i en dold spelare, så att helskärmen kan öppnas direkt i trycket. */
function forladda(lank: HTMLElement): void {
  const id = lank.dataset.trailer!;
  if (film && filmId === id && film.isConnected) return;
  film?.remove();
  const v = document.createElement("video") as IosVideo;
  v.playsInline = true;
  v.setAttribute("playsinline", "");
  v.preload = "auto";
  v.disablePictureInPicture = true;
  v.className = "titel-trailerfil";
  v.setAttribute("aria-hidden", "true");
  v.tabIndex = -1;
  v.style.cssText = "position:fixed;left:0;bottom:0;width:2px;height:2px;opacity:0;pointer-events:none;";
  v.src = filAdress(id);
  v.addEventListener("loadedmetadata", () => { v.currentTime = start(lank); }, { once: true });
  v.addEventListener("error", () => {
    // Filen gick inte (borttagen): YouTube som förut.
    delete lank.dataset.filKlar;
    v.remove();
    if (film === v) film = null;
  });
  document.body.append(v);
  film = v;
  filmId = id;
}

/** Frågar servern om trailern blivit en fil, tills den är det (eller det tagit för lång tid). */
function vanta(lank: HTMLElement): void {
  clearTimeout(fraga);
  const id = lank.dataset.trailer!;
  const borjan = performance.now();
  const kolla = async () => {
    if (!lank.isConnected || performance.now() - borjan > FRAGA_MAX_MS) return;
    try {
      const r = await fetch(`/api/proxy/mobil/trailerfil-lage/${encodeURIComponent(id)}`, { credentials: "same-origin" });
      const d = (await r.json()) as { klar?: boolean; hamtas?: boolean; start?: number | null };
      if (d.klar) {
        lank.dataset.filKlar = "1";
        if (d.start) lank.dataset.filStart = String(d.start);
        forladda(lank);
        return;
      }
      if (!d.hamtas) return; // gick inte att hämta: YouTube
    } catch { /* försök igen */ }
    fraga = window.setTimeout(kolla, FRAGA_MS);
  };
  fraga = window.setTimeout(kolla, FRAGA_MS);
}

function filIHelskarm(lank: HTMLElement): boolean {
  const v = film;
  if (!v || filmId !== lank.dataset.trailer || v.readyState < 1 || typeof v.webkitEnterFullscreen !== "function") return false;
  try {
    v.webkitEnterFullscreen();
  } catch {
    return false;
  }
  v.muted = false;
  if (v.ended) v.currentTime = start(lank);
  void v.play().catch(() => { /* Safaris knappar finns */ });
  v.addEventListener("webkitendfullscreen", () => {
    v.pause();
    v.currentTime = start(lank);
  }, { once: true });
  return true;
}

function oppna(lank: HTMLAnchorElement, e: Event): void {
  const dialog = document.querySelector<HTMLDialogElement>("[data-trailerspelare]");
  const ruta = dialog?.querySelector<HTMLElement>("[data-trailer-ruta]");
  const id = lank.dataset.trailer;
  if (!dialog || !ruta || !id) return;
  e.preventDefault();
  if (lank.dataset.filKlar && filIHelskarm(lank)) return;
  if (lank.dataset.filKlar) {
    // Filen, men helskärmen gick inte (inte laddad än, eller ingen iPhone): i panelen.
    const v = document.createElement("video");
    v.controls = true;
    v.playsInline = true;
    v.setAttribute("playsinline", "");
    v.autoplay = true;
    v.src = filAdress(id);
    v.addEventListener("loadedmetadata", () => { v.currentTime = start(lank); }, { once: true });
    ruta.replaceChildren(v);
  } else {
    const iframe = document.createElement("iframe");
    const q = new URLSearchParams({ autoplay: "1", playsinline: "1", rel: "0", modestbranding: "1" });
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(id)}?${q}`;
    iframe.title = lank.dataset.trailerNamn || "Trailer";
    iframe.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture";
    iframe.allowFullscreen = true;
    iframe.referrerPolicy = "strict-origin-when-cross-origin";
    ruta.replaceChildren(iframe);
  }
  dialog.querySelector("[data-trailer-namn]")!.textContent = lank.dataset.trailerNamn || "Trailer";
  dialog.querySelector<HTMLAnchorElement>("[data-trailer-extern]")!.href = lank.href;
  dialog.showModal();
}

function init(): void {
  const dialog = document.querySelector<HTMLDialogElement>("[data-trailerspelare]");
  if (!dialog || dialog.dataset.init) return;
  dialog.dataset.init = "1";
  // Ljudet ska sluta när panelen stängs.
  dialog.addEventListener("close", () => dialog.querySelector("[data-trailer-ruta]")?.replaceChildren());
  // Tryck utanför panelen stänger den.
  dialog.addEventListener("click", (e) => e.target === dialog && dialog.close());
}

document.addEventListener("click", (e) => {
  const lank = (e.target as Element).closest?.<HTMLAnchorElement>("a[data-trailer]");
  if (lank) oppna(lank, e);
});
document.addEventListener("mobil:titeltrailer", (e) => {
  const lank = (e as CustomEvent).detail.lank as HTMLElement;
  if (lank.dataset.filKlar) forladda(lank);
  else if (lank.dataset.filHamtas) vanta(lank);
});
document.addEventListener("astro:before-swap", () => {
  clearTimeout(fraga);
  film?.pause();
  film = null;
  filmId = "";
});
document.addEventListener("astro:page-load", init);
