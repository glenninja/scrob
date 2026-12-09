// Scrob Mobile – the Shelf in the browser: filter and sort (Y2).
// The choices are saved, so the Shelf looks the same next time.
type Filter = "all" | "movie" | "series" | "watchlist";
type Sort = "watched" | "added" | "title" | "rating" | "year" | "watchlist-added" | "imdb" | "rt" | "audience";
type WatchlistType = "all" | "movie" | "series";
interface ShelfState { filter: Filter; sort: Sort; watchlistSort: Sort; watchlistType: WatchlistType; unratedOnly: boolean }
const KEY = "mobile:shelf";

// Before the move to English names the state was stored under "mobil:hyllan" with Swedish fields
// and values. Translate it once, save it under the new key and remove the old one.
const OLD_KEY = "mobil:hyllan";
const OLD_FILTER: Record<string, Filter> = { allt: "all", film: "movie", serie: "series", "att-se": "watchlist" };
const OLD_SORT: Record<string, Sort> = {
  sett: "watched", tillagd: "added", ao: "title", betyg: "rating", ar: "year", attse: "watchlist-added",
  imdb: "imdb", rt: "rt", publik: "audience",
};
const OLD_WATCHLIST_TYPE: Record<string, WatchlistType> = { alla: "all", film: "movie", serie: "series" };

function migrateOldState(): void {
  let raw: string | null;
  try { raw = localStorage.getItem(OLD_KEY); } catch { return; }
  if (raw === null) return;
  try {
    if (localStorage.getItem(KEY) === null) {
      const old = JSON.parse(raw) as Record<string, unknown>;
      const s: Partial<ShelfState> = {};
      const pick = <T>(map: Record<string, T>, v: unknown): T | undefined =>
        typeof v === "string" && Object.prototype.hasOwnProperty.call(map, v) ? map[v] : undefined;
      const filter = pick(OLD_FILTER, old.filter);
      const sort = pick(OLD_SORT, old.sortering);
      const watchlistSort = pick(OLD_SORT, old.sortAttse);
      const watchlistType = pick(OLD_WATCHLIST_TYPE, old.attse);
      if (filter) s.filter = filter;
      if (sort) s.sort = sort;
      if (watchlistSort) s.watchlistSort = watchlistSort;
      if (watchlistType) s.watchlistType = watchlistType;
      if (typeof old.ejbetyg === "boolean") s.unratedOnly = old.ejbetyg;
      localStorage.setItem(KEY, JSON.stringify(s));
    }
  } catch { /* unreadable old state: start from the defaults */ }
  try { localStorage.removeItem(OLD_KEY); } catch { /* private mode */ }
}

// The sort options follow the tab. Under the watchlist nothing is watched or rated yet, so there it
// sorts by when it was added, ratings from the sources I chose to show (Settings), release year and name.
const SORT_ALL: [Sort, string][] = [
  ["watched", "Senast sedda"], ["added", "Senast tillagda"], ["title", "A–Ö"], ["rating", "Mitt betyg"], ["year", "Utgivningsår"],
];
const SORT_WATCHLIST: [Sort, string][] = [
  ["watchlist-added", "Senast tillagda"], ["imdb", "IMDb"], ["audience", "Publik (popcorn)"], ["rt", "Kritiker (tomat)"],
  ["year", "Utgivningsår"], ["title", "A–Ö"],
];
const isSource = (s: Sort): s is "imdb" | "rt" | "audience" => s === "imdb" || s === "rt" || s === "audience";
const num = (v: string | undefined): number => (v === undefined || v === "" ? -1 : Number(v));

const EMPTY: Record<Filter, string> = {
  all: "Hyllan är tom. Det som finns i Jellyfin hamnar här.",
  movie: "Inga filmer än.",
  series: "Inga serier än.",
  watchlist: "Att se är tom. Håll inne på en affisch för att lägga till.",
};
// Under the watchlist, when limited to movies or series.
const EMPTY_WATCHLIST: Record<"movie" | "series", string> = {
  movie: "Inga filmer i Att se.",
  series: "Inga serier i Att se.",
};
const NAMES_WATCHLIST: Record<"movie" | "series", [string, string]> = {
  movie: ["film i Att se", "filmer i Att se"], series: ["serie i Att se", "serier i Att se"],
};
const NAMES: Record<Filter, [string, string]> = {
  all: ["titel", "titlar"], movie: ["film", "filmer"], series: ["serie", "serier"], watchlist: ["titel i Att se", "titlar i Att se"],
};

// The rating and watchlist state are read from the link, which the quick menu keeps current when they change.
const linkData = (p: HTMLElement) => p.querySelector<HTMLElement>("[data-quick]")?.dataset;
const myRating = (p: HTMLElement): number => Number(linkData(p)?.rating ?? -1);

function compare(s: Sort) {
  const sv = new Intl.Collator("sv");
  return (a: HTMLElement, b: HTMLElement): number => {
    const A = a.dataset, B = b.dataset;
    if (s === "title") return sv.compare(A.title ?? "", B.title ?? "");
    // Highest first; anything without a value last, and equal values by when it was added to the watchlist.
    if ((isSource(s) || s === "year") && num(A[s]) !== num(B[s])) return num(B[s]) - num(A[s]);
    if (s === "watchlist-added" || isSource(s)) return (B.watchlistAdded ?? "").localeCompare(A.watchlistAdded ?? "");
    if (s === "rating") {
      const ratingA = myRating(a), ratingB = myRating(b);
      if (ratingA !== ratingB) return ratingB - ratingA;
    }
    if (s === "added") return (B.added ?? "").localeCompare(A.added ?? "");
    // Most recently watched; never watched last, newest added first.
    return (B.watched || "0" + (B.added ?? "")).localeCompare(A.watched || "0" + (A.added ?? ""));
  };
}

function init(): void {
  const grid = document.querySelector<HTMLElement>("[data-grid]");
  if (!grid || grid.dataset.init) return;
  grid.dataset.init = "1";
  const tabs = [...document.querySelectorAll<HTMLButtonElement>("[data-filter]")];
  const subnav = document.querySelector<HTMLElement>("[data-subnav]")!;
  const watchlistButtons = [...subnav.querySelectorAll<HTMLButtonElement>("[data-watchlist-type]")];
  const select = document.querySelector<HTMLSelectElement>("[data-sort]")!;
  const count = document.querySelector<HTMLElement>("[data-count]")!;
  const empty = document.querySelector<HTMLElement>("[data-empty]")!;
  const search = document.querySelector<HTMLInputElement>("[data-search]")!;
  const unrated = document.querySelector<HTMLButtonElement>("[data-unrated]")!;
  const items = [...grid.querySelectorAll<HTMLElement>("[data-item]")];

  let state: ShelfState = { filter: "all", sort: "watched", watchlistSort: "watchlist-added", watchlistType: "all", unratedOnly: false };
  const sources = (select.dataset.sources ?? "imdb,rt,audience").split(",");
  migrateOldState();
  try { state = { ...state, ...JSON.parse(localStorage.getItem(KEY) || "{}") }; } catch { /* first time */ }
  // The "Hela Att se" link on Home opens the Shelf with the watchlist selected.
  const requested = new URLSearchParams(location.search).get("show");
  if (requested && requested in NAMES) state.filter = requested as Filter;

  function show(): void {
    const { filter } = state;
    const watchlistTab = filter === "watchlist";
    tabs.forEach((f) => f.setAttribute("aria-selected", String(f.dataset.filter === filter)));
    // The options follow the tab; a saved choice that is not there is replaced by the first one.
    const selectState = watchlistTab ? "watchlist" : "all";
    const options = watchlistTab ? SORT_WATCHLIST.filter(([id]) => !isSource(id) || sources.includes(id)) : SORT_ALL;
    const saved = watchlistTab ? state.watchlistSort : state.sort;
    const sort = options.some(([id]) => id === saved) ? saved : options[0][0];
    if (select.dataset.state !== selectState) {
      select.replaceChildren(...options.map(([id, name]) => new Option(name, id)));
      select.dataset.state = selectState;
    }
    select.value = sort;
    // The All / Movies / Series choice is only shown under the watchlist, with a count per choice.
    subnav.hidden = !watchlistTab;
    const watchlistType: WatchlistType = ["all", "movie", "series"].includes(state.watchlistType) ? state.watchlistType : "all";
    // "Ej betygsatt" means watched but not yet rated, so it does not fit under the watchlist.
    unrated.hidden = watchlistTab;
    unrated.setAttribute("aria-pressed", String(state.unratedOnly));
    const onlyUnrated = state.unratedOnly && !watchlistTab;
    const query = search.value.trim().toLocaleLowerCase("sv");
    const inWatchlist = { all: 0, movie: 0, series: 0 };
    let n = 0;
    for (const p of items) {
      const type = p.dataset.type;
      // A watched movie no longer belongs to the watchlist (same rule as in the backend).
      const watchlist = linkData(p)?.watchlist === "1" && !(type === "movie" && p.dataset.watched);
      if (watchlist) {
        inWatchlist.all++;
        if (type === "movie" || type === "series") inWatchlist[type]++;
      }
      const inTab = watchlistTab
        ? watchlist && (watchlistType === "all" || type === watchlistType)
        : p.dataset.inJellyfin === "1" && (filter === "all" || type === filter);
      const ratingOk = !onlyUnrated || (!!p.dataset.watched && myRating(p) < 0);
      const searchOk = !query || (p.dataset.title ?? "").includes(query);
      const visible = inTab && ratingOk && searchOk;
      p.hidden = !visible;
      if (visible) n++;
    }
    grid.append(...[...items].sort(compare(sort)));
    for (const b of watchlistButtons) {
      const id = b.dataset.watchlistType as WatchlistType;
      b.setAttribute("aria-pressed", String(id === watchlistType));
      b.querySelector<HTMLElement>("[data-n]")!.textContent = String(inWatchlist[id]);
    }
    const subset = watchlistTab && watchlistType !== "all" ? watchlistType : null;
    const [one, many] = subset ? NAMES_WATCHLIST[subset] : NAMES[filter];
    count.textContent = `${n} ${n === 1 ? one : many}`;
    empty.hidden = n > 0;
    if (query || onlyUnrated) empty.textContent = "Inget matchar.";
    else empty.textContent = subset ? EMPTY_WATCHLIST[subset] : EMPTY[filter];
    localStorage.setItem(KEY, JSON.stringify(state));
  }

  tabs.forEach((f, i) => {
    f.addEventListener("click", () => { state.filter = f.dataset.filter as Filter; show(); });
    f.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      const step = e.key === "ArrowRight" ? 1 : -1;
      const next = tabs[(i + step + tabs.length) % tabs.length];
      next.focus();
      next.click();
    });
  });
  watchlistButtons.forEach((b) => b.addEventListener("click", () => { state.watchlistType = b.dataset.watchlistType as WatchlistType; show(); }));
  search.addEventListener("input", show);
  unrated.addEventListener("click", () => { state.unratedOnly = !state.unratedOnly; show(); });
  select.addEventListener("change", () => {
    if (state.filter === "watchlist") state.watchlistSort = select.value as Sort;
    else state.sort = select.value as Sort;
    show();
  });
  // Something removed from the watchlist does not disappear from the view right away, so Undo feels
  // right; it is re-sorted the next time the filter changes.
  show();
}

document.addEventListener("astro:page-load", init);
