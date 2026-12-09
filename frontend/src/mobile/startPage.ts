// Scrob Mobile – the start page is /m. Fork-owned file (branch mobil), wired in
// with one line in src/middleware.ts.
//
// A logged-in user who goes to / (e.g. after logging in) is sent to /m.
// "Öppna gamla Scrob" in Settings goes via /m/classic, which sets a cookie so
// that / shows classic Scrob. The next visit to /m removes the cookie again.
//
// The same call also moves visitors from the old Swedish page addresses
// (/m/hyllan, /m/titel/film/123 …) to the new ones, since notifications that
// were already sent and bookmarks on the home screen point to them, and moves
// the old cookies (mobil_tema, mobil_kallor, scrob_klassisk) to their new names.

export const CLASSIC_COOKIE = "scrob_classic";

interface CookieOptions {
  path?: string;
  maxAge?: number;
  sameSite?: "lax";
  httpOnly?: boolean;
}

interface Cookies {
  get(name: string): { value: string } | undefined;
  delete(name: string, opt?: { path?: string }): void;
  set?(name: string, value: string, opt?: CookieOptions): void;
}

export interface MobileRedirect {
  location: string;
  status: 302 | 308;
}

// ── Old page addresses ──────────────────────────────────────────────────────

const OLD_PAGES: Record<string, string> = {
  "/m/utforska": "/m/explore",
  "/m/hyllan": "/m/shelf",
  "/m/historik": "/m/history",
  "/m/sok": "/m/search",
  "/m/installningar": "/m/settings",
  "/m/klassisk": "/m/classic",
};

const OLD_TYPES: Record<string, string> = { film: "movie", serie: "series" };

// Query parameters: old name -> [new name, translated values].
const OLD_PARAMS: Record<string, Record<string, [string, Record<string, string>]>> = {
  "/m/shelf": { visa: ["show", { "att-se": "watchlist" }] },
  "/m/history": { vy: ["view", { sett: "watched", kalender: "calendar" }], till: ["until", {}] },
  title: { varfor: ["reason", {}] },
};

function translateQuery(search: string, params: Record<string, [string, Record<string, string>]> | undefined): string {
  if (!search || !params) return search;
  const out = new URLSearchParams();
  for (const [key, value] of new URLSearchParams(search)) {
    const rule = params[key];
    if (rule) out.append(rule[0], rule[1][value] ?? value);
    else out.append(key, value);
  }
  const s = out.toString();
  return s ? `?${s}` : "";
}

/** The new address for an old Swedish page address, or null. */
export function newAddress(pathname: string, search = ""): string | null {
  const p = pathname.replace(/\/+$/, "");
  const page = OLD_PAGES[p];
  if (page) return `${page}${translateQuery(search, OLD_PARAMS[page])}`;
  const t = /^\/m\/titel\/(film|serie)\/(\d+)(\/mer)?$/.exec(p);
  if (t) return `/m/title/${OLD_TYPES[t[1]]}/${t[2]}${t[3] ? "/more" : ""}${translateQuery(search, OLD_PARAMS.title)}`;
  return null;
}

// ── Old cookies ─────────────────────────────────────────────────────────────

const ONE_YEAR = { path: "/", maxAge: 60 * 60 * 24 * 400, sameSite: "lax" } as const;

/** Old cookie -> new cookie, value translation and the options the new one gets. */
const OLD_COOKIES: [string, string, (v: string) => string, CookieOptions][] = [
  ["mobil_tema", "mobile_theme", (v) => (v === "biograf" ? "cinema" : v), ONE_YEAR],
  ["mobil_kallor", "mobile_sources", (v) => v.split(",").map((k) => (k === "publik" ? "audience" : k)).join(","), ONE_YEAR],
  ["scrob_klassisk", CLASSIC_COOKIE, (v) => v, { path: "/", sameSite: "lax", httpOnly: true, maxAge: 60 * 60 * 24 * 30 }],
];

/** Reads each old cookie if the new one is missing, sets the new one and removes the old one. */
export function migrateCookies(cookies: Cookies): void {
  for (const [oldName, newName, translate, opt] of OLD_COOKIES) {
    const old = cookies.get(oldName)?.value;
    if (old === undefined) continue;
    if (cookies.get(newName) === undefined && cookies.set) cookies.set(newName, translate(old), opt);
    cookies.delete(oldName, { path: "/" });
  }
}

/** Where the middleware should send the visitor, or null to carry on. */
export function mobileStart(url: string | URL, cookies: Cookies, loggedIn: boolean): MobileRedirect | null {
  const { pathname, search } = typeof url === "string" ? new URL(url, "http://x") : url;
  const moved = newAddress(pathname, search);
  if (moved) return { location: moved, status: 308 };
  if (!loggedIn) return null;
  migrateCookies(cookies);
  const classic = cookies.get(CLASSIC_COOKIE)?.value === "1";
  if (pathname === "/" && !classic) return { location: "/m", status: 302 };
  if (classic && (pathname === "/m" || pathname === "/m/")) cookies.delete(CLASSIC_COOKIE, { path: "/" });
  return null;
}
