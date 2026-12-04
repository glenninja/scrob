// Scrob Mobil – startsidan är /m. Fork-egen fil (grenen mobil), inkopplad med
// en rad i src/middleware.ts.
//
// En inloggad användare som går till / (t.ex. efter inloggningen) skickas till
// /m. "Öppna gamla Scrob" i Inställningar går via /m/klassisk, som sätter en
// cookie så att / visar gamla Scrob. Nästa besök i /m tar bort cookien igen.

export const KLASSISK_COOKIE = "scrob_klassisk";

interface Kakor {
  get(namn: string): { value: string } | undefined;
  delete(namn: string, opt?: { path?: string }): void;
}

export function mobilStart(pathname: string, kakor: Kakor, inloggad: boolean): string | null {
  if (!inloggad) return null;
  const klassisk = kakor.get(KLASSISK_COOKIE)?.value === "1";
  if (pathname === "/" && !klassisk) return "/m";
  if (klassisk && (pathname === "/m" || pathname === "/m/")) kakor.delete(KLASSISK_COOKIE, { path: "/" });
  return null;
}
