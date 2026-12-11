// Scrob Mobile – the mobile app is the only interface. Wired in with one line in
// src/middleware.ts.
//
// A logged-in user who opens any page outside /m (the old interface, / after
// logging in) is sent to /m. The old login pages lead to /m/login. Requests to
// /api/, /logout and files (icons, scripts, the service worker) are left alone.
//
// The same call also moves visitors from the old Swedish page addresses
// (/m/hyllan, /m/titel/film/123 …) to the new ones, since notifications that
// were already sent and bookmarks on the home screen point to them, and moves
// the old cookies (mobil_tema, mobil_kallor) to their new names.

/** Cookies from the time classic Scrob could be opened; removed when seen. */
const CLASSIC_COOKIES = ["scrob_classic", "scrob_klassisk"];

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
  "/m/klassisk": "/m",
  "/m/classic": "/m",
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

/** Pages a logged-out visitor may open; the rest of /m needs a login. */
export const LOGIN_PAGES = ["/m/login", "/m/welcome"];

/** The login page for a logged-out visitor, with the page to come back to afterwards. */
export function loginAddress(pathname: string, search = ""): string {
  const inApp = pathname.startsWith("/m/") && !LOGIN_PAGES.includes(pathname.replace(/\/+$/, ""));
  return inApp ? `/m/login?next=${encodeURIComponent(pathname + search)}` : "/m/login";
}

/** True for paths that are not pages of the interface and must never be redirected. */
function passesThrough(pathname: string): boolean {
  return pathname.startsWith("/api/") || pathname === "/logout" || pathname.startsWith("/_") || /\.[a-z0-9]+$/i.test(pathname);
}

/** Where the middleware should send the visitor, or null to carry on. */
export function mobileStart(url: string | URL, cookies: Cookies, loggedIn: boolean): MobileRedirect | null {
  const { pathname, search } = typeof url === "string" ? new URL(url, "http://x") : url;
  const moved = newAddress(pathname, search);
  if (moved) return { location: moved, status: 308 };
  if (passesThrough(pathname)) return null;
  const inApp = pathname === "/m" || pathname.startsWith("/m/");
  if (!loggedIn) {
    if (pathname === "/login" || pathname === "/register") return { location: `/m/login${search}`, status: 302 };
    return null;
  }
  migrateCookies(cookies);
  for (const name of CLASSIC_COOKIES) if (cookies.get(name) !== undefined) cookies.delete(name, { path: "/" });
  if (LOGIN_PAGES.includes(pathname.replace(/\/+$/, ""))) return { location: "/m", status: 302 };
  if (!inApp) return { location: "/m", status: 302 };
  return null;
}
