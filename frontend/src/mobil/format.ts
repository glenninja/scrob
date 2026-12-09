// Scrob Mobil – svensk formatering. Rena funktioner, testas i test/mobil-format.test.mjs.

export const TIDSZON = "Europe/Stockholm";

const VECKODAGAR = ["söndag", "måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag"];
const MANADER = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"];

/** Backend skickar naiva UTC-tider ("2026-12-03T21:04:00"). */
export function tolkaUtc(iso: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
}

// Bara siffror från Intl: Node i omnibus-avbilden saknar svenska lokaldata
// (small-icu), så namn på dagar och månader tar vi från egna listor.
function delar(d: Date): { ar: number; man: number; dag: number; vd: number; tim: number } {
  const f = new Intl.DateTimeFormat("en-US", {
    timeZone: TIDSZON, year: "numeric", month: "numeric", day: "numeric", hour: "numeric", hourCycle: "h23",
  }).formatToParts(d);
  const v = (t: string) => Number(f.find((p) => p.type === t)?.value ?? 0);
  const ar = v("year"), man = v("month"), dag = v("day");
  const vd = new Date(Date.UTC(ar, man - 1, dag)).getUTCDay();
  return { ar, man, dag, vd, tim: v("hour") % 24 };
}

function dagnummer(d: Date): number {
  const p = delar(d);
  return Math.floor(Date.UTC(p.ar, p.man - 1, p.dag) / 86_400_000);
}

function versal(s: string): string {
  return `${s.charAt(0).toUpperCase()}${s.slice(1)}`;
}

/** "i dag", "i går", "i lördags" (inom en vecka) eller "3 dec". */
export function narSett(iso: string, nu: Date = new Date()): string {
  const d = tolkaUtc(iso);
  const skillnad = dagnummer(nu) - dagnummer(d);
  if (skillnad <= 0) return "i dag";
  if (skillnad === 1) return "i går";
  const p = delar(d);
  if (skillnad < 7) return `i ${VECKODAGAR[p.vd]}s`;
  return `${p.dag} ${MANADER[p.man - 1]}`;
}

function dygnsdel(tim: number): string {
  if (tim < 5) return "natt";
  if (tim < 10) return "morgon";
  if (tim < 12) return "förmiddag";
  if (tim < 17) return "eftermiddag";
  if (tim < 23) return "kväll";
  return "natt";
}

/** "Torsdag kväll" – överraden på Hem. */
export function dagOchTid(nu: Date = new Date()): string {
  const { vd, tim } = delar(nu);
  return `${versal(VECKODAGAR[vd])} ${dygnsdel(tim)}`;
}

/** Undertexten på betygskortet. */
export function nyssSettText(typ: "film" | "sasong", sasong: number | null, ar: number | null, sett: string, nu?: Date): string {
  const nar = narSett(sett, nu);
  if (typ === "sasong") return `Säsong ${sasong}, sedd klart ${nar}`;
  return ar ? `Film från ${ar}, sedd ${nar}` : `Film, sedd ${nar}`;
}

/** Undertexten i Fortsätt: "Säsong 2, avsnitt 5" (+ avsnittets namn om det är ett riktigt namn). */
export function avsnittText(sasong: number | null, avsnitt: number | null, titel?: string | null): string {
  const bas = `Säsong ${sasong ?? "?"}, avsnitt ${avsnitt ?? "?"}`;
  const riktig = titel && !/^(episode|avsnitt)\s*\d+$/i.test(titel.trim());
  return riktig ? `${bas}: ${titel}` : bas;
}

/** Förloppet i säsongen före nästa avsnitt, 0–1. */
export function forlopp(avsnitt: number | null, antal: number | null): number {
  if (!avsnitt || !antal || antal <= 0) return 0;
  return Math.min(1, Math.max(0, (avsnitt - 1) / antal));
}

/** "6 kvar" i säsongen, räknat från nästa avsnitt. */
export function kvarText(avsnitt: number | null, antal: number | null): string {
  if (!avsnitt || !antal) return "";
  const kvar = Math.max(0, antal - avsnitt + 1);
  return kvar === 1 ? "sista" : `${kvar} kvar`;
}

/** Svenskt decimaltal: 8.2 -> "8,2", 9 -> "9". */
export function decimal(v: number, siffror = 1): string {
  return Number.isInteger(v) ? String(v) : v.toFixed(siffror).replace(".", ",");
}

/** 155 -> "2 h 35 min", 45 -> "45 min". */
export function langdText(min: number | null | undefined): string {
  if (!min || min <= 0) return "";
  const h = Math.floor(min / 60), m = min % 60;
  if (!h) return `${m} min`;
  return m ? `${h} h ${m} min` : `${h} h`;
}

export interface Kalla { nyckel: "imdb" | "rt" | "publik"; namn: string; varde: string; etikett: string }

/** IMDb och RT som visas på kort och titelsidan (U4, T2). Tomma källor hoppas över. */
export function kallor(b: { imdb: number | null; rt: number | null; rt_publik: number | null } | null): Kalla[] {
  if (!b) return [];
  const ut: Kalla[] = [];
  if (b.imdb != null) {
    const v = b.imdb.toFixed(1).replace(".", ",");
    ut.push({ nyckel: "imdb", namn: "IMDb", varde: v, etikett: `IMDb ${v} av 10` });
  }
  if (b.rt != null) {
    const v = Math.round(b.rt);
    ut.push({ nyckel: "rt", namn: "Kritiker", varde: `${v} %`, etikett: `Rotten Tomatoes kritiker ${v} procent` });
  }
  if (b.rt_publik != null) {
    const v = Math.round(b.rt_publik);
    ut.push({ nyckel: "publik", namn: "Publik", varde: `${v} %`, etikett: `Rotten Tomatoes publik ${v} procent` });
  }
  return ut;
}

/** Statusen på en affisch (U5). */
export function statusText(s: string | null | undefined): string {
  switch (s) {
    case "jellyfin": return "I Jellyfin";
    case "hamtas": return "Hämtas";
    case "begard": return "Begärd";
    default: return "";
  }
}

/** Ett datum utan tid ("2026-12-16") som "16 dec". */
export function datumText(iso: string | null | undefined): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso ?? "");
  return m ? `${Number(m[3])} ${MANADER[Number(m[2]) - 1]}` : "";
}

const MANADER_LANG = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december"];

/** "2026-11" -> "November 2026" (eller bara "November" i år). */
export function manadRubrik(manad: string, nu: Date = new Date()): string {
  const [ar, man] = manad.split("-").map(Number);
  const namn = MANADER_LANG[man - 1] ?? "";
  const iAr = delar(nu).ar === ar;
  return `${versal(namn)}${iAr ? "" : ` ${ar}`}`;
}

/** Dagrubrik i Historik: "I dag", "I går", "Lördag 22 nov". */
export function dagRubrik(datum: string, nu: Date = new Date()): string {
  const [ar, man, dag] = datum.split("-").map(Number);
  const utc = Date.UTC(ar, man - 1, dag);
  const skillnad = dagnummer(nu) - Math.floor(utc / 86_400_000);
  if (skillnad === 0) return "I dag";
  if (skillnad === 1) return "I går";
  const vd = VECKODAGAR[new Date(utc).getUTCDay()];
  return `${versal(vd)} ${dag} ${MANADER[man - 1]}`;
}

/** Kalenderns rutor från fran (en måndag) till söndagen i tills vecka. Dagar efter till blir null. */
export function kalenderCeller(fran: string, till: string): (string | null)[] {
  const ut: (string | null)[] = [];
  const d = new Date(`${fran}T12:00:00Z`);
  const slut = new Date(`${till}T12:00:00Z`);
  const sondag = new Date(slut);
  sondag.setUTCDate(slut.getUTCDate() + ((7 - slut.getUTCDay()) % 7));
  for (; d <= sondag; d.setUTCDate(d.getUTCDate() + 1)) {
    const iso = d.toISOString().slice(0, 10);
    ut.push(iso <= till ? iso : null);
  }
  return ut;
}

/** "2026-11-02", "2026-12-06" -> "2 nov – 6 dec" (med år om det inte är i år). */
export function periodRubrik(fran: string, till: string, nu: Date = new Date()): string {
  const iAr = String(delar(nu).ar);
  const del = (iso: string) => `${datumText(iso)}${iso.slice(0, 4) === iAr ? "" : ` ${iso.slice(0, 4)}`}`;
  return `${del(fran)} – ${del(till)}`;
}
