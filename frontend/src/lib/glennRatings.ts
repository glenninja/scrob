// glenn fork: data for the rating foot under posters (RatingFoot.astro).
// One request per page render to the fork-only /glenn-ratings/map, shared by
// every poster in that request; titles not cached yet are filled in by the
// browser (RatingFoot's script) as they scroll into view.

const BACKEND_PORT = (import.meta.env.BACKEND_PORT as string | undefined) ?? "7331";
const BASE = `http://localhost:${BACKEND_PORT}`;

export type FootSource = "imdb" | "tomatometer" | "popcornmeter";
export type FootValues = Partial<Record<FootSource, number>>;

export type FootItem = "tmdb" | "imdb" | "critics" | "audience" | "mine";
export interface FootShow { desktop: FootItem[]; mobile: FootItem[] }
export const FOOT_DEFAULT: FootShow = { desktop: ["imdb", "critics", "audience", "mine"], mobile: ["imdb", "critics", "mine"] };

export interface FootContext {
  values: Record<string, FootValues>;
  stale: Set<string>;
  show: FootShow;
}

const cache = new WeakMap<App.Locals, Promise<FootContext | null>>();

/** Null when the user has no MDBList key (or the call fails): cards keep upstream's badges. */
export function footContext(locals: App.Locals): Promise<FootContext | null> {
  const token: string | undefined = locals.token;
  if (!token) return Promise.resolve(null);
  const hit = cache.get(locals);
  if (hit) return hit;
  const ctx = fetch(`${BASE}/glenn-ratings/map`, { headers: { Authorization: `Bearer ${token}` } })
    .then((r) => (r.ok ? r.json() : null))
    .then((d: { has_api_key: boolean; values: Record<string, FootValues>; stale: string[]; show?: FootShow } | null) =>
      d && d.has_api_key ? { values: d.values ?? {}, stale: new Set(d.stale ?? []), show: d.show ?? FOOT_DEFAULT } : null)
    .catch(() => null);
  cache.set(locals, ctx);
  return ctx;
}

/** Which sort (if any) the foot should highlight, from the page URL. */
export function footSortKey(url: URL): "tmdb" | "user" | null {
  const sort = url.searchParams.get("sort");
  const category = url.searchParams.get("category");
  if (sort === "user_rating") return "user";
  if (sort === "rating" || category === "top_rated") return "tmdb";
  return null;
}

/** Classes that hide a foot item on the devices where the user turned it off.
 *  The value the list is sorted by always stays visible. */
export function footOff(k: FootItem, show: FootShow, sorted: boolean): string {
  if (sorted) return "";
  return [show.desktop.includes(k) ? "" : "off-d", show.mobile.includes(k) ? "" : "off-m"].filter(Boolean).join(" ");
}
