// Scrob Mobile – calls from the server (SSR) to the backend. Fork-owned file.
// The client calls /api/proxy/... instead (see home/client.ts).
import { translate, type Lang } from "./i18n";

const BACKEND_PORT = (import.meta.env.BACKEND_PORT as string | undefined) ?? "7331";
const BASE = `http://localhost:${BACKEND_PORT}`;

export interface JustWatchedItem {
  key: string;
  type: "movie" | "season";
  title: string;
  year: number | null;
  season: number | null;
  episode_count: number | null;
  poster: string | null;
  backdrop: string | null;
  watched_at: string;
  rating_target: Record<string, string | number | null>;
}

export type Delivery = "jellyfin" | "downloading" | "missing";

/** A row in Continue: a series with its next episode, or a movie in progress. */
export interface ContinueItem {
  type: "series" | "movie";
  tmdb_id: number | null;
  title: string;
  poster: string | null;
  backdrop: string | null;
  last_watched_at: string | null;
  is_new?: boolean;
  status?: Delivery;
  /** How much has been downloaded (0–100) when status is "downloading". */
  download_percent?: number | null;
  // series
  show_id?: number;
  show_tmdb_id?: number | null;
  episode_title?: string | null;
  season?: number | null;
  episode?: number | null;
  season_episode_count?: number | null;
  episodes_left?: number | null;
  image?: string | null;
  // movie
  progress?: number;
  minutes_left?: number | null;
}

/** Ready to Watch: what is in the watchlist and available in Jellyfin. */
export interface ReadyItem {
  list_item_id: number;
  media_id: number;
  type: "movie" | "series";
  tmdb_id: number | null;
  tvdb_id: number | null;
  title: string;
  year: number | null;
  poster: string | null;
  is_new: boolean;
}

/** New Since Last Visit: released items from what is monitored in Sonarr and Radarr. */
export interface NewItem {
  type: "movie" | "series";
  tmdb_id: number | null;
  tvdb_id: number | null;
  title: string;
  poster: string | null;
  text: string;
  status: Delivery;
  /** How much has been downloaded (0–100) when status is "downloading". */
  percent?: number | null;
  is_new: boolean;
  date: string | null;
}

export interface UpcomingItem {
  tmdb_id: number | null;
  tvdb_id: number | null;
  title: string;
  poster: string | null;
  date: string;
  season: number | null;
  episode: number | null;
  premiere: boolean;
  count: number;
}

export type HomeSection = "new" | "continue" | "ready" | "upcoming";

export interface Home {
  just_watched: JustWatchedItem[];
  new: NewItem[];
  continue: ContinueItem[];
  ready: ReadyItem[];
  upcoming: UpcomingItem[];
  order: HomeSection[];
  last_visit: string | null;
  services: { sonarr: boolean; radarr: boolean };
}

export type MediaKind = "movie" | "series";
export type Status = "jellyfin" | "requested" | "downloading" | null;

export interface ExternalRatings {
  imdb: number | null;
  rt: number | null;
  rt_audience: number | null;
}

/** A card in Explore, search and on person pages. */
export interface Card {
  type: MediaKind;
  tmdb_id: number;
  title: string;
  year: number | null;
  date: string | null;
  poster: string | null;
  backdrop: string | null;
  overview?: string;
  reason?: string;
  status: Status;
  /** How much has been downloaded (0–100) when status is "downloading". */
  percent?: number | null;
  in_watchlist: boolean;
  watched: boolean;
  my_rating: number | null;
  ratings: ExternalRatings | null;
  genres?: number[];
  /** Featured only: the title's logo, a textless poster and the YouTube key of the trailer. */
  logo?: string | null;
  textless_poster?: string | null;
  trailer?: string | null;
  /** The trailer exists as a file on the server (played without YouTube): /mobile/trailer-files/{trailer}.mp4. */
  trailer_file?: boolean;
  /** Measured on the server: where the trailer starts (s) and the picture area inside black borders [x, y, w, h, W, H]. */
  trailer_start?: number;
  trailer_crop?: number[];
  /** For You only: "Liknar Oppenheimer", runtime or number of seasons, genres, facts and themes. */
  similar_to?: string | null;
  extent?: string | null;
  genre_names?: string[];
  facts?: string[];
  themes?: string[];
}

export interface More {
  trailer: { youtube: string; name: string; ready?: boolean; downloading?: boolean; start?: number | null } | null;
  similar: Card[];
  director: { name: string; id: number; cards: Card[] } | null;
}

export interface Explore {
  featured: Card[];
  for_you: Card[];
  popular_movies: Card[];
  popular_series: Card[];
  in_cinemas_soon?: Card[];
  new_series?: Card[];
  has_seeds: boolean;
  /** How many suggestions this week's For You stack had to begin with. */
  stack_total?: number;
  stack_controls?: StackControls;
  trailer_sound?: boolean;
  stack_autoplay?: boolean;
}

/** Attributes for long press (quickMenu.ts) on a TMDB card. `lang` is for the subtitle (Film/Movie). */
export function quickData(k: Card, lang: Lang = "sv"): Record<string, string> {
  const d: Record<string, string> = {
    "data-quick": "",
    "data-type": k.type,
    "data-tmdb": String(k.tmdb_id),
    "data-name": k.title,
    "data-subtitle": [translate(lang, k.type === "movie" ? "common.kind.movie" : "common.kind.series"), k.year].filter(Boolean).join(", "),
    "data-watchlist": k.in_watchlist ? "1" : "0",
    "data-genres": (k.genres ?? []).join(","),
    "data-watched": k.watched ? "1" : "0",
    "data-in-jellyfin": k.status === "jellyfin" ? "1" : "0",
    "data-can-dismiss": "1",
  };
  if (k.my_rating != null) d["data-rating"] = String(k.my_rating);
  return d;
}

/** Attributes for long press on a poster without a full Card (Continue, Coming Soon,
 * the calendar, search). The watchlist state and the rating are then fetched when the menu opens. */
export function quick(type: MediaKind, tmdbId: number | null | undefined, name: string, subtitle: string): Record<string, string> {
  if (!tmdbId) return {};
  return { "data-quick": "", "data-type": type, "data-tmdb": String(tmdbId), "data-name": name, "data-subtitle": subtitle };
}

export interface Person {
  id: number;
  name: string;
  image: string | null;
  department: string | null;
  titles: Card[];
}

export interface Episode {
  number: number;
  title: string;
  date: string | null;
  aired: boolean;
  watched: boolean;
  runtime: number | null;
}

export interface Season {
  number: number;
  name: string | null;
  year: number | null;
  episode_count: number;
  watched_count: number;
  in_jellyfin: boolean;
  my_rating: number | null;
  episodes: Episode[];
}

export interface Title {
  type: MediaKind;
  tmdb_id: number;
  tvdb_id?: number | null;
  media_id: number | null;
  title: string;
  original_title: string | null;
  year: number | null;
  end_year?: number | null;
  ongoing?: boolean;
  date?: string | null;
  runtime?: number | null;
  genres: string[];
  overview: string;
  tagline: string | null;
  poster: string | null;
  backdrop: string | null;
  directors?: string[];
  created_by?: string[];
  cast: string[];
  ratings: ExternalRatings | null;
  tmdb_rating: number | null;
  my_rating: number | null;
  status: Status;
  watched: boolean;
  last_watched_at: string | null;
  seasons?: Season[];
  watchlist: { list_id: number | null; item_id: number | null };
  imdb_id: string | null;
}

export interface ShelfItem {
  type: MediaKind;
  tmdb_id: number | null;
  tvdb_id: number | null;
  title: string;
  year: number | null;
  poster: string | null;
  last_watched_at: string | null;
  added_at: string | null;
  my_rating: number | null;
  in_jellyfin: boolean;
  in_watchlist: boolean;
  /** When the title was added to the watchlist (for sorting there). */
  watchlist_added_at?: string | null;
  /** IMDb (0–10), critics and audience (percent) for what is in the watchlist. */
  ratings?: ExternalRatings | null;
}

export interface HistoryRow {
  type: "movie" | "episode";
  tmdb_id: number | null;
  tvdb_id?: number | null;
  title: string;
  poster: string | null;
  year?: number | null;
  time: string;
  first_time: string;
  text?: string;
  my_rating?: number | null;
  season?: number | null;
  /** The row holds the last episode of a season that has fully aired: the season can be rated. */
  season_finale?: boolean;
  season_rating?: number | null;
}

export interface History {
  from: string;
  until: string;
  today: string;
  previous: string;
  next: string | null;
  days: { date: string; rows: HistoryRow[] }[];
  calendar: Record<string, string | null>;
  totals: { movies: number; episodes: number; minutes?: number; top?: string | null };
}

async function fetchJson<T>(token: string, path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`, { headers: { Authorization: `Bearer ${token}` } });
  if (!res.ok) throw new Error(`${path} ${res.status}`);
  return res.json();
}

export const fetchHome = (token: string) => fetchJson<Home>(token, "/mobile/home");
export const fetchExplore = (token: string) => fetchJson<Explore>(token, "/mobile/explore");
export const fetchPerson = (token: string, id: number) => fetchJson<Person>(token, `/mobile/person/${id}`);
export const fetchShelf = (token: string) => fetchJson<{ titles: ShelfItem[] }>(token, "/mobile/shelf");
export const fetchWatched = (token: string) => fetchJson<{ titles: ShelfItem[] }>(token, "/mobile/history/watched");
export const fetchHistory = (token: string, until?: string) =>
  fetchJson<History>(token, `/mobile/history${until ? `?until=${encodeURIComponent(until)}` : ""}`);
export const fetchTitle = (token: string, type: MediaKind, id: number) => fetchJson<Title>(token, `/mobile/title/${type}/${id}`);
export const fetchMore = (token: string, type: MediaKind, id: string) => fetchJson<More>(token, `/mobile/title/${type}/${id}/more`);

/** Image via the backend's image proxy (same as tmdbImageUrl in lib/api.ts). */
export function image(path: string | null | undefined, size = "w342"): string | null {
  if (!path) return null;
  if (/^https?:\/\//.test(path)) {
    const tmdb = /image\.tmdb\.org\/t\/p\/[^/]+(\/.+)$/.exec(path);
    if (tmdb) return `/api/proxy/media/image/${size}${tmdb[1]}`;
    const tvdb = /artworks\.thetvdb\.com(\/.+)$/.exec(path);
    if (tvdb) return `/api/proxy/media/image/tvdb${tvdb[1]}`;
    return path;
  }
  return `/api/proxy/media/image/${size}${path.startsWith("/") ? path : `/${path}`}`;
}

/** Link to the title page. Series that only exist at TheTVDB open in classic Scrob. */
export function titleLink(type: MediaKind, tmdbId: number | null, tvdbId?: number | null): string | null {
  if (tmdbId) return `/m/title/${type}/${tmdbId}`;
  return type === "series" && tvdbId ? `/show/tvdb/${tvdbId}` : null;
}

/** Classic Scrob pages reload fully; pages in the mobile app swap the view without reloading. */
export const isMobile = (href: string | null | undefined) => !!href && href.startsWith("/m/");

export type Theme = "cinema" | "streaming" | "scrob";
// The names and descriptions below are in Swedish; the translated texts are
// common.theme.<id> and common.theme.<id>.description (see i18n/common.ts).
export const THEMES: { id: Theme; name: string; description: string; bg: string; surface: string; accent: string }[] = [
  { id: "cinema", name: "Biograf", description: "Varm svart, bärnsten och serif", bg: "#0d0c0b", surface: "#201d1a", accent: "#f5b74a" },
  { id: "streaming", name: "Streaming", description: "Blåsvart med glas, vitt och SF", bg: "#080b12", surface: "#1c2230", accent: "#ffffff" },
  { id: "scrob", name: "Scrob", description: "Neutral svart, lila och Inter", bg: "#09090b", surface: "#232327", accent: "#c084fc" },
];
export function isTheme(v: unknown): v is Theme {
  return v === "cinema" || v === "streaming" || v === "scrob";
}
export type RatingSourceId = "imdb" | "rt" | "audience";
// Translated: common.source.<id> and common.source.<id>.description (see i18n/common.ts).
export const RATING_SOURCES: { id: RatingSourceId; name: string; description: string }[] = [
  { id: "imdb", name: "IMDb", description: "Betyg 1–10 från IMDb" },
  { id: "rt", name: "Kritiker", description: "Rotten Tomatoes, andel positiva recensioner" },
  { id: "audience", name: "Publik", description: "Rotten Tomatoes, andel nöjda tittare" },
];
/** The mobile_sources cookie: "imdb,rt", or "-" for none. If it is missing, all are shown. */
export function readSources(cookie: string | undefined | null): RatingSourceId[] {
  const all = RATING_SOURCES.map((k) => k.id);
  if (!cookie) return all;
  const selected = cookie.split(",");
  return all.filter((id) => selected.includes(id));
}
export function sourcesCookie(selected: RatingSourceId[]): string {
  return selected.length ? selected.join(",") : "-";
}
export type StackControls = "both" | "swipe" | "buttons";
export interface ForYouPrefs {
  liked: string[];
  avoided: string[];
  from_year: number | null;
  type: "both" | "movie" | "series";
  featured_cadence: "day" | "week";
}
export interface Settings {
  theme: Theme;
  sources?: RatingSourceId[];
  for_you?: ForYouPrefs;
  stack_controls?: StackControls;
  trailer_sound?: boolean;
  stack_autoplay?: boolean;
  genres?: { id: string; name: string }[];
  language?: "sv" | "en";
}
export function fetchSettings(token: string): Promise<Settings> {
  return fetchJson(token, "/mobile/settings");
}

// ── Requests to Radarr/Sonarr (B1–B3) ───────────────────────────────────────
export type RequestStage = "none" | "requested" | "waiting" | "downloading" | "downloaded";
export interface RequestStatus { stage: RequestStage; percent?: number | null; time_left?: string | null }
export type SeasonChoice = "all" | "future" | "selected";
export interface RequestPanel {
  configured: boolean;
  service: "Radarr" | "Sonarr";
  exists?: boolean;
  status?: RequestStatus;
  profiles?: { id: number; name: string }[];
  root_folders?: { path: string; free_gb: number | null }[];
  defaults?: { profile: number | null; root_folder: string | null; seasons: SeasonChoice };
  seasons?: { number: number; monitored: boolean; files: number; episodes: number }[];
}
