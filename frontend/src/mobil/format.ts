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

/** "i dag", "i går", "i lördags" (inom en vecka) eller "3 dec". */
export function narSett(iso: string, nu: Date = new Date()): string {
  const d = tolkaUtc(iso);
  const skillnad = dagnummer(nu) - dagnummer(d);
  if (skillnad <= 0) return "i dag";
  if (skillnad === 1) return "i går";
  if (skillnad < 7) return `i ${VECKODAGAR[delar(d).vd]}s`;
  const p = delar(d);
  return `${p.dag} ${MANADER[p.man - 1]}`;
}

/** "Torsdag kväll" – överraden på Hem. */
export function dagOchTid(nu: Date = new Date()): string {
  const { vd, tim } = delar(nu);
  const del =
    tim < 5 ? "natt" : tim < 10 ? "morgon" : tim < 12 ? "förmiddag" : tim < 17 ? "eftermiddag" : tim < 23 ? "kväll" : "natt";
  const dag = VECKODAGAR[vd];
  return `${dag.charAt(0).toUpperCase()}${dag.slice(1)} ${del}`;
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
  return h ? (m ? `${h} h ${m} min` : `${h} h`) : `${m} min`;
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
  if (b.rt != null) ut.push({ nyckel: "rt", namn: "Kritiker", varde: `${Math.round(b.rt)} %`, etikett: `Rotten Tomatoes kritiker ${Math.round(b.rt)} procent` });
  if (b.rt_publik != null) ut.push({ nyckel: "publik", namn: "Publik", varde: `${Math.round(b.rt_publik)} %`, etikett: `Rotten Tomatoes publik ${Math.round(b.rt_publik)} procent` });
  return ut;
}

/** Statusen på en affisch (U5). */
export function statusText(s: string | null | undefined): string {
  return s === "jellyfin" ? "I Jellyfin" : s === "hamtas" ? "Hämtas" : s === "begard" ? "Begärd" : "";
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
  return `${namn.charAt(0).toUpperCase()}${namn.slice(1)}${iAr ? "" : ` ${ar}`}`;
}

/** Dagrubrik i Historik: "I dag", "I går", "Lördag 22 nov". */
export function dagRubrik(datum: string, nu: Date = new Date()): string {
  const [ar, man, dag] = datum.split("-").map(Number);
  const d = Math.floor(Date.UTC(ar, man - 1, dag) / 86_400_000);
  const skillnad = dagnummer(nu) - d;
  if (skillnad === 0) return "I dag";
  if (skillnad === 1) return "I går";
  const vd = VECKODAGAR[new Date(Date.UTC(ar, man - 1, dag)).getUTCDay()];
  return `${vd.charAt(0).toUpperCase()}${vd.slice(1)} ${dag} ${MANADER[man - 1]}`;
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
