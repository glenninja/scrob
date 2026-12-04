// Scrob Mobil: de fyra flikarna och vilken som är aktiv för en sökväg.
// Fork-egen fil (grenen mobil i glenninja/scrob).

export type FlikId = "hem" | "utforska" | "hyllan" | "historik";

export interface Flik {
  id: FlikId;
  namn: string;
  href: string;
}

export const MOBIL_BAS = "/m";

export const FLIKAR: readonly Flik[] = [
  { id: "hem", namn: "Hem", href: `${MOBIL_BAS}` },
  { id: "utforska", namn: "Utforska", href: `${MOBIL_BAS}/utforska` },
  { id: "hyllan", namn: "Hyllan", href: `${MOBIL_BAS}/hyllan` },
  { id: "historik", namn: "Historik", href: `${MOBIL_BAS}/historik` },
];

/** Fliken som ska vara markerad för en sökväg, eller null (t.ex. Inställningar). */
export function aktivFlik(pathname: string): FlikId | null {
  const p = pathname.replace(/\/+$/, "") || "/";
  if (p === MOBIL_BAS) return "hem";
  for (const f of FLIKAR) {
    if (f.id !== "hem" && (p === f.href || p.startsWith(`${f.href}/`))) return f.id;
  }
  return null;
}
