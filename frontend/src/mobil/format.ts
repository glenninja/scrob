// Scrob Mobil – svensk formatering. Rena funktioner, testas i test/mobil-format.test.mjs.

export const TIDSZON = "Europe/Stockholm";

const VECKODAGAR = ["söndag", "måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag"];

/** Backend skickar naiva UTC-tider ("2026-12-03T21:04:00"). */
export function tolkaUtc(iso: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
}

function delar(d: Date): { ar: number; man: number; dag: number; vd: number; tim: number } {
  const f = new Intl.DateTimeFormat("sv-SE", {
    timeZone: TIDSZON, year: "numeric", month: "numeric", day: "numeric", hour: "numeric", hour12: false, weekday: "short",
  }).formatToParts(d);
  const v = (t: string) => f.find((p) => p.type === t)?.value ?? "";
  const vdKort = v("weekday").replace(".", "");
  const vd = ["sön", "mån", "tis", "ons", "tors", "fre", "lör"].indexOf(vdKort);
  return { ar: +v("year"), man: +v("month"), dag: +v("day"), vd, tim: +v("hour") % 24 };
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
  return new Intl.DateTimeFormat("sv-SE", { timeZone: TIDSZON, day: "numeric", month: "short" }).format(d).replace(".", "");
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
