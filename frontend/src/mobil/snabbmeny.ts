// Scrob Mobil – långtryck på en affisch öppnar snabbmenyn (Y4).
// En affisch deltar om den har data-snabb (typ, tmdb, namn, ev. betyg och att-se).
// Menyn visar först det affischen vet och hämtar sedan titelns läge
// (/mobil/meny): Att se, betyg, om den är sedd, Jellyfin och Radarr/Sonarr.
// Valen följer läget: Begär, Sök igen nu, Ångra begäran, Ta bort (från NAS:en)
// (med bekräftelse), betyg för det jag sett, Att se och Inte intresserad.
import "./drapanel";
import { sparaBetyg } from "./betyg";
import { visaToast } from "./toast";

const VANTA_MS = 450;
const RORELSE_PX = 10;

let timer: number | undefined;
let start: { x: number; y: number } | null = null;
let utlost = false;
let sluktTill = 0; // klick fram till denna tid hör till långtrycket

interface ArrLage {
  tjanst: string;
  nare: boolean;
  far_andra: boolean;
  finns?: boolean;
  status?: { steg: string; procent?: number | null; kvar?: string | null };
  har_filer?: boolean;
  saknade_sasonger?: number[];
}
interface MenyLage {
  att_se: boolean;
  betyg: number | null;
  sett: boolean;
  i_jellyfin: boolean;
  sasonger: { nummer: number; betyg: number | null }[];
  arr: ArrLage | null;
}

/** Titeln menyn just nu gäller, så att svar för en tidigare affisch ignoreras. */
let aktuell: { el: HTMLElement; typ: string; tmdb: string; namn: string; lage: MenyLage | null } | null = null;

const CHIP: Record<string, string> = {
  bock: '<path d="M5 12.5 10 17.5 19 7"/>',
  klocka: '<circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/>',
  pil: '<path d="M12 5v12M6 12l6 6 6-6"/>',
  saknas: '<circle cx="12" cy="12" r="8"/><path d="M12 8v5M12 16h.01"/>',
};

type Chip = { text: string; ikon: keyof typeof CHIP; ton?: "ok" | "fara" | "aktiv"; procent?: number | null; kvar?: string | null };

/** Titeln ligger i Jellyfin (eller är nedladdad och på väg dit). */
export function iJellyfin(m: MenyLage): boolean {
  const a = m.arr;
  return Boolean(m.i_jellyfin || a?.har_filer || a?.status?.steg === "klar");
}

/**
 * Chipet i huvudet, ur det servern svarat. Det visas bara när läget säger något
 * nytt: att en titel saknas framgår av Begär-valet, och I Jellyfin är en bock på
 * affischen, samma som i rutnäten.
 */
export function chipFor(m: MenyLage): Chip | null {
  const a = m.arr;
  const s = a?.status;
  if (s?.steg === "hamtas") return { text: `Hämtas · ${s.procent ?? 0} %`, ikon: "pil", ton: "aktiv", procent: s.procent ?? 0, kvar: s.kvar };
  if (iJellyfin(m)) return null;
  if (s?.steg === "vantar") return { text: "Begärd · väntar på release", ikon: "klocka" };
  if (s?.steg === "begard") return { text: "Begärd · letar efter release", ikon: "klocka" };
  if (a && !a.nare) return { text: `${a.tjanst} svarar inte`, ikon: "saknas", ton: "fara" };
  return null;
}

/** Läget innan servern svarat: det affischens hörnikon redan visar. */
function lageFranAffisch(el: HTMLElement): string {
  return el.querySelector<HTMLElement>("[data-lage]")?.dataset.lage ?? (el.dataset.har === "1" ? "jellyfin" : "");
}

function chipFranAffisch(lage: string): Chip | null {
  if (lage === "begard") return { text: "Begärd", ikon: "klocka" };
  if (lage === "hamtas") return { text: "Hämtas", ikon: "pil", ton: "aktiv" };
  return null;
}

function visaChip(meny: HTMLElement, c: Chip | null, jellyfin: boolean, laddar = false): void {
  const tumme = meny.querySelector<HTMLElement>("[data-snabb-tumme]")!;
  tumme.toggleAttribute("data-jellyfin", jellyfin);
  // Utan affisch finns ingen bock att sätta, så då står det i klartext.
  if (jellyfin && tumme.hidden) c = { text: "I Jellyfin", ikon: "bock", ton: "ok" };
  const chip = meny.querySelector<HTMLElement>("[data-snabb-chip]")!;
  chip.hidden = !c;
  const stapel = meny.querySelector<HTMLElement>("[data-snabb-stapel]")!;
  stapel.hidden = c?.procent == null;
  if (!c) return;
  chip.querySelector("[data-chip-ikon]")!.innerHTML = CHIP[c.ikon];
  chip.querySelector("[data-chip-text]")!.textContent = c.text;
  if (c.ton) chip.dataset.ton = c.ton; else delete chip.dataset.ton;
  chip.setAttribute("aria-busy", laddar ? "true" : "false");
  stapel.querySelector<HTMLElement>("[data-stapel-fyll]")!.style.width = `${c.procent ?? 0}%`;
  stapel.querySelector("[data-stapel-kvar]")!.textContent = c.kvar ? `${c.kvar} kvar` : "";
}

const q = <T extends Element = HTMLButtonElement>(meny: Element, sel: string) => meny.querySelector<T>(sel)!;

function visaSiffror(meny: HTMLElement, betyg: number | null): void {
  meny.querySelectorAll<HTMLButtonElement>("[data-snabb-satt]").forEach((b) => {
    b.setAttribute("aria-pressed", String(betyg != null && Math.round(betyg) === Number(b.dataset.snabbSatt)));
  });
}

/** Visa valen som passar läget. Utan svar från servern syns bara Att se (och Inte intresserad). */
function visaVal(meny: HTMLElement, typ: string, m: MenyLage | null): void {
  const a = m?.arr ?? null;
  const steg = a?.status?.steg;
  const far = !!(a?.nare && a.far_andra);
  const iBibliotek = !!(m?.i_jellyfin || a?.har_filer);

  const begar = q(meny, "[data-snabb-begar]");
  const saknade = a?.saknade_sasonger ?? [];
  const nyBegaran = far && !a!.finns && !iBibliotek;
  const flerSasonger = far && typ === "serie" && !!a!.finns && saknade.length > 0 && steg !== "hamtas";
  begar.hidden = !(nyBegaran || flerSasonger);
  let tom = "Begär";
  if (flerSasonger) tom = saknade.length === 1 ? `Begär säsong ${saknade[0]}` : "Begär fler säsonger";
  begar.dataset.tom = tom;
  begar.dataset.steg = "ingen";
  q(begar, "[data-etikett]").textContent = tom;

  const sok = q(meny, "[data-snabb-sok]");
  sok.hidden = !(far && a!.finns && (steg === "begard" || steg === "vantar"));
  sok.disabled = false;
  q(meny, "[data-sok-under]").textContent = a ? `${a.tjanst} letar efter en release direkt` : "";

  const angra = q(meny, "[data-snabb-angra]");
  angra.hidden = !(far && a!.finns && !a!.har_filer && steg !== "hamtas" && steg !== "klar");
  angra.disabled = false;
  q(meny, "[data-angra-under]").textContent = a ? `Tar bort den ur ${a.tjanst}` : "";

  q(meny, "[data-snabb-ta-bort]").hidden = !(far && a!.har_filer);

  const siffror = q<HTMLElement>(meny, "[data-snabb-betygrad]");
  siffror.hidden = !(typ === "film" && m?.sett);
  visaSiffror(meny, m?.betyg ?? null);

  const sasRuta = q<HTMLElement>(meny, "[data-snabb-sasonger]");
  const lista = q<HTMLElement>(meny, "[data-snabb-sasong-lista]");
  lista.replaceChildren();
  for (const s of typ === "serie" ? m?.sasonger ?? [] : []) {
    const b = document.createElement("button");
    b.type = "button";
    b.dataset.betygsatt = "";
    b.dataset.mediaTyp = "series";
    b.dataset.tmdb = aktuell?.tmdb ?? "";
    b.dataset.sasong = String(s.nummer);
    b.dataset.namn = `${aktuell?.namn ?? ""}, säsong ${s.nummer}`;
    b.dataset.tom = `Säsong ${s.nummer} · –`;
    b.dataset.satt = `Säsong ${s.nummer} ·`;
    if (s.betyg != null) b.dataset.nuvarande = String(s.betyg);
    const et = document.createElement("span");
    et.dataset.etikett = "";
    et.textContent = s.betyg != null ? `Säsong ${s.nummer} · ${String(s.betyg).replace(".", ",")}` : `Säsong ${s.nummer} · –`;
    b.append(et);
    b.setAttribute("aria-label", s.betyg != null ? `Säsong ${s.nummer}, ditt betyg ${s.betyg}. Ändra` : `Sätt betyg för säsong ${s.nummer}`);
    lista.append(b);
  }
  sasRuta.hidden = lista.childElementCount === 0;
}

function visaVy(meny: HTMLElement, vy: "val" | "bekrafta"): void {
  meny.querySelectorAll<HTMLElement>("[data-snabb-vy]").forEach((v) => (v.hidden = v.dataset.snabbVy !== vy));
}

async function hamtaLage(meny: HTMLElement, typ: string, tmdb: string): Promise<void> {
  const mitt = aktuell;
  try {
    const r = await fetch(`/api/proxy/mobil/meny/${typ}/${tmdb}`, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    const lage = (await r.json()) as MenyLage;
    if (aktuell !== mitt || !mitt) return; // menyn gäller nu en annan affisch
    mitt.lage = lage;
    const d = mitt.el.dataset;
    d.attSe = lage.att_se ? "1" : "0";
    if (lage.betyg != null) d.betyg = String(lage.betyg); else delete d.betyg;
    q(meny, "[data-snabb-att-se]").setAttribute("aria-pressed", String(lage.att_se));
    visaChip(meny, chipFor(lage), iJellyfin(lage));
    visaVal(meny, typ, lage);
  } catch {
    if (aktuell !== mitt) return;
    visaChip(meny, { text: "Läget gick inte att hämta", ikon: "saknas", ton: "fara" }, meny.querySelector("[data-snabb-tumme]")!.hasAttribute("data-jellyfin"));
  }
}

function bildFor(el: HTMLElement): string | null {
  const img = el.querySelector("img") ?? el.closest("li, [data-snabb-yta]")?.querySelector("img");
  return img?.currentSrc || img?.getAttribute("src") || null;
}

function oppna(el: HTMLElement): void {
  const meny = document.querySelector<HTMLDialogElement>("[data-snabbmeny]");
  if (!meny) return;
  const d = el.dataset;
  const typ = d.typ ?? "film";
  const tmdb = d.tmdb ?? "";
  aktuell = { el, typ, tmdb, namn: d.namn ?? "", lage: null };

  q(meny, "[data-snabb-namn]").textContent = d.namn ?? "";
  q(meny, "[data-snabb-under]").textContent = d.under ?? "";
  const src = bildFor(el);
  const tumme = q<HTMLElement>(meny, "[data-snabb-tumme]");
  tumme.hidden = !src;
  if (src) q<HTMLImageElement>(meny, "[data-snabb-bild]").src = src;
  q<HTMLAnchorElement>(meny, "[data-snabb-oppna]").href = el.dataset.href ?? el.closest("a")?.getAttribute("href") ?? "#";

  for (const sel of ["[data-snabb-att-se]", "[data-snabb-ej]", "[data-snabb-begar]"]) {
    const b = q(meny, sel);
    b.dataset.typ = typ;
    b.dataset.tmdb = tmdb;
    b.dataset.namn = d.namn ?? "";
  }
  const attSe = q(meny, "[data-snabb-att-se]");
  attSe.hidden = !tmdb;
  attSe.setAttribute("aria-pressed", d.attSe === "1" ? "true" : "false");
  const ej = q(meny, "[data-snabb-ej]");
  ej.hidden = d.ej !== "1";
  ej.dataset.genrer = d.genrer ?? "";

  // Det affischen vet visas direkt; resten när servern svarat.
  const kand: MenyLage | null = d.betyg ? { att_se: d.attSe === "1", betyg: Number(d.betyg), sett: true, i_jellyfin: false, sasonger: [], arr: null } : null;
  visaVy(meny, "val");
  const franAffisch = tmdb ? lageFranAffisch(el) : "";
  visaChip(meny, chipFranAffisch(franAffisch), franAffisch === "jellyfin", true);
  visaVal(meny, typ, kand);

  window.getSelection()?.removeAllRanges();
  meny.showModal();
  navigator.vibrate?.(10);
  if (tmdb) void hamtaLage(meny, typ, tmdb);
}

// ── Valen i menyn ────────────────────────────────────────────────────────────

async function anropa(metod: string, url: string): Promise<void> {
  const r = await fetch(url, { method: metod, credentials: "same-origin" });
  if (!r.ok) {
    let text = "";
    try { text = (await r.json()).detail ?? ""; } catch { /* inget */ }
    throw new Error(typeof text === "string" && text ? text : String(r.status));
  }
}

/** Alla affischer på sidan för en titel. */
function affischer(typ: string, tmdb: string): NodeListOf<HTMLElement> {
  return document.querySelectorAll<HTMLElement>(`[data-snabb][data-typ="${typ}"][data-tmdb="${tmdb}"]`);
}

/** Efter Ångra/Ta bort: affischernas hörnikon och begärknappar stämmer inte längre. */
function glomLage(typ: string, tmdb: string): void {
  for (const el of affischer(typ, tmdb)) {
    el.querySelectorAll(".lage-ikon").forEach((i) => i.remove());
    el.dataset.har = "0";
  }
  document.dispatchEvent(new CustomEvent("mobil:begaran", { detail: { typ, tmdb, status: { steg: "ingen" } } }));
}

document.addEventListener("click", async (e) => {
  const t = e.target as Element;
  const meny = t.closest<HTMLDialogElement>("[data-snabbmeny]");
  if (!meny || !aktuell) return;
  const { typ, tmdb, namn } = aktuell;
  const tjanst = aktuell.lage?.arr?.tjanst ?? (typ === "film" ? "Radarr" : "Sonarr");

  // Ett tryck på bakgrunden, på huvudet eller på ett val som öppnar något annat stänger menyn.
  if (t === meny || t.closest("[data-snabb-oppna], [data-snabb-att-se], [data-snabb-ej], [data-snabb-begar], [data-betygsatt]")) {
    meny.close();
    return;
  }

  const siffra = t.closest<HTMLButtonElement>("[data-snabb-satt]");
  if (siffra) {
    const betyg = Number(siffra.dataset.snabbSatt);
    const forra = aktuell.lage?.betyg ?? null;
    visaSiffror(meny, betyg);
    meny.close();
    if (!(await sparaBetyg({ mediaTyp: "movie", tmdb, namn }, betyg, forra))) visaSiffror(meny, forra);
    return;
  }

  const sok = t.closest<HTMLButtonElement>("[data-snabb-sok]");
  if (sok && !sok.disabled) {
    sok.disabled = true;
    try {
      await anropa("POST", `/api/proxy/mobil/meny/${typ}/${tmdb}/sok`);
      meny.close();
      visaToast(`${tjanst} söker efter ${namn}`);
    } catch (err) {
      sok.disabled = false;
      visaToast(`Sökningen startade inte: ${(err as Error).message}`);
    }
    return;
  }

  const angra = t.closest<HTMLButtonElement>("[data-snabb-angra]");
  if (angra && !angra.disabled) {
    angra.disabled = true;
    try {
      await anropa("DELETE", `/api/proxy/mobil/begaran/${typ}/${tmdb}`);
      meny.close();
      glomLage(typ, tmdb);
      visaToast(`Begäran för ${namn} togs bort`);
    } catch (err) {
      angra.disabled = false;
      visaToast(`Det gick inte att ångra: ${(err as Error).message}`);
    }
    return;
  }

  if (t.closest("[data-snabb-ta-bort]")) {
    const vad = typ === "film" ? "Filmen och filen" : "Serien och alla filer";
    q(meny, "[data-bekrafta-fraga]").textContent = `Ta bort ${namn} från NAS:en?`;
    q(meny, "[data-bekrafta-text]").textContent =
      `${vad} raderas via ${tjanst}. Det går inte att ångra. Det du sett och dina betyg finns kvar.`;
    q(meny, "[data-snabb-ta-bort-ja]").disabled = false;
    visaVy(meny, "bekrafta");
    q(meny, "[data-snabb-ta-bort-nej]").focus();
    return;
  }
  if (t.closest("[data-snabb-ta-bort-nej]")) {
    visaVy(meny, "val");
    return;
  }
  const ja = t.closest<HTMLButtonElement>("[data-snabb-ta-bort-ja]");
  if (ja && !ja.disabled) {
    ja.disabled = true;
    ja.textContent = "Tar bort …";
    try {
      await anropa("DELETE", `/api/proxy/mobil/meny/${typ}/${tmdb}/filer`);
      meny.close();
      glomLage(typ, tmdb);
      visaToast(`${namn} togs bort från NAS:en`);
    } catch (err) {
      ja.disabled = false;
      visaToast(`Det gick inte att ta bort: ${(err as Error).message}`);
    } finally {
      ja.textContent = "Ta bort";
    }
  }
});

// Begäran från menyn (eller någon annanstans) ändrar läget i en öppen meny.
document.addEventListener("mobil:begaran", (e) => {
  const { typ, tmdb, status } = (e as CustomEvent).detail;
  const meny = document.querySelector<HTMLDialogElement>("[data-snabbmeny]");
  if (!meny?.open || !aktuell?.lage?.arr || aktuell.typ !== typ || aktuell.tmdb !== tmdb) return;
  aktuell.lage.arr = { ...aktuell.lage.arr, finns: status.steg !== "ingen", status };
  visaChip(meny, chipFor(aktuell.lage), iJellyfin(aktuell.lage));
  visaVal(meny, typ, aktuell.lage);
});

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
    // En sida kan ta över långtrycket (Utvalt i prov-läget spelar trailern i helskärm).
    if (!document.dispatchEvent(new CustomEvent("mobil:langtryck", { cancelable: true, detail: { el } }))) return;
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
  // Markeringen kan börja i en textnod; då gäller elementet runt den.
  const t = e.target;
  let mal: Element | null = null;
  if (t instanceof Element) mal = t;
  else if (t instanceof Node) mal = t.parentElement;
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

// Håll affischerna i takt med det man ändrat (Att se och betyg), även via Ångra.
document.addEventListener("mobil:att-se", (e) => {
  const { typ, tmdb, pa } = (e as CustomEvent).detail;
  affischer(typ, tmdb).forEach((el) => (el.dataset.attSe = pa ? "1" : "0"));
});
document.addEventListener("mobil:betyg", (e) => {
  const { mediaTyp, tmdb, sasong, betyg } = (e as CustomEvent).detail;
  if (sasong) return;
  const typ = mediaTyp === "movie" ? "film" : "serie";
  affischer(typ, tmdb).forEach((el) => {
    if (betyg == null) delete el.dataset.betyg; else el.dataset.betyg = String(betyg);
    const bricka = el.querySelector<HTMLElement>("[data-bricka]");
    if (bricka) {
      bricka.textContent = betyg == null ? "" : String(betyg);
      bricka.hidden = betyg == null;
    }
  });
});
