// Scrob Mobil – långtryck på en affisch öppnar snabbmenyn (Y4).
// En affisch deltar om den har data-snabb (typ, tmdb, namn, ev. betyg och att-se).
// Vet affischen inte om titeln ligger i Att se (data-att-se saknas), hämtas
// läget när menyn öppnas, så att menyn fungerar likadant överallt.
import "./drapanel";
const VANTA_MS = 450;
const RORELSE_PX = 10;

let timer: number | undefined;
let start: { x: number; y: number } | null = null;
let utlost = false;
let sluktTill = 0; // klick fram till denna tid hör till långtrycket

function visaBetyg(knapp: HTMLButtonElement, betyg: string | undefined): void {
  if (betyg) knapp.dataset.nuvarande = betyg; else delete knapp.dataset.nuvarande;
  knapp.querySelector("[data-etikett]")!.textContent = betyg ? `Ändra betyg, nu ${betyg.replace(".", ",")}` : "Sätt betyg";
}

async function hamtaLage(el: HTMLElement, meny: HTMLDialogElement): Promise<void> {
  const d = el.dataset;
  const betyg = meny.querySelector<HTMLButtonElement>("[data-snabb-betyg]")!;
  const attSe = meny.querySelector<HTMLButtonElement>("[data-snabb-att-se]")!;
  betyg.disabled = attSe.disabled = true;
  meny.setAttribute("aria-busy", "true");
  try {
    const r = await fetch(`/api/proxy/mobil/lage?typ=${d.typ}&tmdb_id=${d.tmdb}`, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    const lage = (await r.json()) as { att_se: boolean; betyg: number | null };
    d.attSe = lage.att_se ? "1" : "0";
    if (lage.betyg != null) d.betyg = String(lage.betyg); else delete d.betyg;
    // Menyn kan ha öppnats för en annan affisch under tiden.
    if (attSe.dataset.tmdb !== d.tmdb || attSe.dataset.typ !== d.typ) return;
    attSe.setAttribute("aria-pressed", lage.att_se ? "true" : "false");
    visaBetyg(betyg, d.betyg);
  } catch {
    // Utan läge går det ändå att betygsätta; Att se-knappen döljs hellre än visar fel.
    attSe.hidden = true;
  } finally {
    betyg.disabled = attSe.disabled = false;
    meny.removeAttribute("aria-busy");
  }
}

function oppna(el: HTMLElement): void {
  const meny = document.querySelector<HTMLDialogElement>("[data-snabbmeny]");
  if (!meny) return;
  const d = el.dataset;
  meny.querySelector("[data-snabb-namn]")!.textContent = d.namn ?? "";
  meny.querySelector("[data-snabb-under]")!.textContent = d.under ?? "";

  const betyg = meny.querySelector<HTMLButtonElement>("[data-snabb-betyg]")!;
  betyg.hidden = !d.tmdb;
  betyg.dataset.mediaTyp = d.typ === "film" ? "movie" : "series";
  betyg.dataset.tmdb = d.tmdb ?? "";
  betyg.dataset.namn = d.namn ?? "";
  visaBetyg(betyg, d.betyg);

  const attSe = meny.querySelector<HTMLButtonElement>("[data-snabb-att-se]")!;
  attSe.hidden = !d.tmdb;
  attSe.dataset.typ = d.typ;
  attSe.dataset.tmdb = d.tmdb ?? "";
  attSe.dataset.namn = d.namn ?? "";
  attSe.setAttribute("aria-pressed", d.attSe === "1" ? "true" : "false");

  const ej = meny.querySelector<HTMLButtonElement>("[data-snabb-ej]")!;
  ej.hidden = d.ej !== "1";
  ej.dataset.typ = d.typ;
  ej.dataset.tmdb = d.tmdb ?? "";
  ej.dataset.namn = d.namn ?? "";
  ej.dataset.genrer = d.genrer ?? "";

  const lank = el.dataset.href ?? el.closest("a")?.getAttribute("href") ?? "#";
  meny.querySelector<HTMLAnchorElement>("[data-snabb-oppna]")!.href = lank;
  window.getSelection()?.removeAllRanges();
  meny.showModal();
  navigator.vibrate?.(10);
  if (d.tmdb && d.attSe === undefined) void hamtaLage(el, meny);
}

function avbryt(): void {
  clearTimeout(timer);
  start = null;
}

document.addEventListener("pointerdown", (e) => {
  // Titeln och betygen under en affisch (data-snabb-yta) hör till affischen.
  const mal = e.target as Element;
  const el = mal.closest<HTMLElement>("[data-snabb]") ?? mal.closest("[data-snabb-yta]")?.querySelector<HTMLElement>("[data-snabb]") ?? null;
  utlost = false;
  if (!el || (e.pointerType === "mouse" && e.button !== 0)) return;
  start = { x: e.clientX, y: e.clientY };
  timer = window.setTimeout(() => {
    utlost = true;
    oppna(el);
  }, VANTA_MS);
});
document.addEventListener("pointermove", (e) => {
  if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > RORELSE_PX) avbryt();
});
document.addEventListener("pointerup", () => {
  if (utlost) sluktTill = performance.now() + 600;
  utlost = false;
  avbryt();
});
document.addEventListener("pointercancel", avbryt);
// Safaris egen meny och textmarkering ska inte starta på en affisch.
const iAffisch = (e: Event) => e.target instanceof Element && !!e.target.closest("[data-snabb], [data-snabb-yta]");
document.addEventListener("contextmenu", (e) => { if (iAffisch(e)) e.preventDefault(); });
// Markering stoppas utanför fält (tema.css gör samma sak för Safari).
document.addEventListener("selectstart", (e) => {
  const mal = e.target instanceof Node ? (e.target instanceof Element ? e.target : e.target.parentElement) : null;
  if (!mal?.closest("input, textarea, [contenteditable='true']")) e.preventDefault();
});
document.addEventListener("scroll", avbryt, { passive: true, capture: true });
// Klicket som kommer när fingret släpps efter ett långtryck ska varken öppna
// titeln eller stänga menyn (det landar ofta på menyns bakgrund).
document.addEventListener("click", (e) => {
  if (utlost || performance.now() < sluktTill) {
    e.preventDefault();
    e.stopPropagation();
    sluktTill = 0;
  }
}, true);

// Menyn stängs när man valt något i den; betyg- och Att se-klienterna gör resten.
document.addEventListener("click", (e) => {
  const t = e.target as Element;
  const meny = t.closest<HTMLDialogElement>("[data-snabbmeny]");
  if (!meny) return;
  if (t === meny || t.closest("[data-snabb-att-se], [data-snabb-oppna], [data-snabb-ej]")) meny.close();
  else if (t.closest("[data-snabb-betyg]")) meny.close();
});

// Håll affischerna i takt med det man ändrat (Att se och betyg), även via Ångra.
document.addEventListener("mobil:att-se", (e) => {
  const { typ, tmdb, pa } = (e as CustomEvent).detail;
  document.querySelectorAll<HTMLElement>(`[data-snabb][data-typ="${typ}"][data-tmdb="${tmdb}"]`)
    .forEach((el) => (el.dataset.attSe = pa ? "1" : "0"));
});
document.addEventListener("mobil:betyg", (e) => {
  const { mediaTyp, tmdb, sasong, betyg } = (e as CustomEvent).detail;
  if (sasong) return;
  const typ = mediaTyp === "movie" ? "film" : "serie";
  document.querySelectorAll<HTMLElement>(`[data-snabb][data-typ="${typ}"][data-tmdb="${tmdb}"]`).forEach((el) => {
    if (betyg == null) delete el.dataset.betyg; else el.dataset.betyg = String(betyg);
    const bricka = el.querySelector<HTMLElement>("[data-bricka]");
    if (bricka) {
      bricka.textContent = betyg == null ? "" : String(betyg);
      bricka.hidden = betyg == null;
    }
  });
});
