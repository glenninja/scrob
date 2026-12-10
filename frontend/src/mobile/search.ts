// Scrob Mobile – search in the browser (U6). Searches while typing and saves
// the recent searches in localStorage on the phone.
import { image, titleLink } from "./api";
import { statusText } from "./format";
import { currentLang, t } from "./i18n";

interface TitleHit {
  type: "movie" | "series";
  tmdb_id: number;
  title: string;
  year: number | null;
  poster: string | null;
  status: string | null;
  in_watchlist: boolean;
  watched: boolean;
}
interface PersonHit { id: number; name: string; image: string | null; known_for: string[]; department: string | null }

const KEY = "mobile:search:recent";
// Before the move to English names the list was stored under "mobil:sok:senaste" (same form).
const OLD_KEY = "mobil:sok:senaste";
const MAX_RECENT = 8;
const MAX_SUGGESTIONS = 8;

/** Move the recent searches to the new key once, then remove the old one. */
function migrateOldRecent(): void {
  try {
    const old = localStorage.getItem(OLD_KEY);
    if (old === null) return;
    if (localStorage.getItem(KEY) === null) localStorage.setItem(KEY, old);
    localStorage.removeItem(OLD_KEY);
  } catch { /* private mode: nothing to move */ }
}

const recent = (): string[] => {
  try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch { return []; }
};
function saveRecent(q: string): void {
  const list = [q, ...recent().filter((x) => x.toLowerCase() !== q.toLowerCase())].slice(0, MAX_RECENT);
  localStorage.setItem(KEY, JSON.stringify(list));
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function thumb(src: string | null, round = false): HTMLElement {
  const box = el("span", round ? "thumb round" : "thumb");
  if (src) {
    const img = el("img");
    img.src = src;
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    box.append(img);
  }
  return box;
}

const DEPARTMENTS = ["Acting", "Directing", "Writing", "Production"];
const department = (d: string | null): string =>
  d && DEPARTMENTS.includes(d) ? t(`shelf.search.department.${d.toLowerCase()}`) : t("shelf.search.person");

function row(href: string, th: HTMLElement, title: string, subtitle: (string | HTMLElement)[]): HTMLLIElement {
  const li = el("li");
  const a = el("a", "row");
  a.href = href;
  const meta = el("span", "meta");
  meta.append(el("span", "t", title));
  const s = el("span", "s");
  subtitle.forEach((u, i) => {
    if (i) s.append(", ");
    s.append(u);
  });
  meta.append(s);
  a.append(th, meta);
  li.append(a);
  return li;
}

function titleRow(hit: TitleHit): HTMLLIElement {
  const typeName = t(hit.type === "movie" ? "shelf.search.movie" : "shelf.search.series");
  const subtitle: (string | HTMLElement)[] = [hit.year ? `${typeName} ${hit.year}` : typeName];
  const st = statusText(hit.status, currentLang());
  if (st) subtitle.push(el("span", hit.status === "jellyfin" ? "jf" : "", st.charAt(0).toLowerCase() + st.slice(1)));
  else if (hit.watched) subtitle.push(t("shelf.search.watched"));
  if (hit.in_watchlist) subtitle.push(t("shelf.search.inWatchlist"));
  const li = row(titleLink(hit.type, hit.tmdb_id) ?? "#", thumb(image(hit.poster, "w185")), hit.title, subtitle);
  // Long press opens the quick menu, as on the posters; the rating is fetched when it opens.
  const a = li.querySelector<HTMLAnchorElement>("a")!;
  Object.assign(a.dataset, {
    quick: "", type: hit.type, tmdb: String(hit.tmdb_id), name: hit.title,
    subtitle: [typeName, hit.year].filter(Boolean).join(", "),
  });
  return li;
}

function personRow(p: PersonHit): HTMLLIElement {
  const subtitle = [department(p.department)];
  if (p.known_for.length) subtitle.push(t("shelf.search.knownFor", { titles: p.known_for.slice(0, 2).join(` ${t("shelf.search.and")} `) }));
  return row(`/m/person/${p.id}`, thumb(image(p.image, "w185"), true), p.name, subtitle);
}

function showResults(list: HTMLElement, titles: TitleHit[], people: PersonHit[], peopleFirst: boolean): void {
  const titleRows = titles.map((hit) => titleRow(hit));
  const personRows = people.map((p) => personRow(p));
  list.replaceChildren(...(peopleFirst ? [...personRows, ...titleRows] : [...titleRows, ...personRows]));
}

function init(): void {
  const field = document.querySelector<HTMLInputElement>("[data-search]");
  if (!field || field.dataset.init) return;
  field.dataset.init = "1";
  migrateOldRecent();
  const results = document.querySelector<HTMLElement>("[data-results]")!;
  const message = document.querySelector<HTMLElement>("[data-message]")!;
  const recentSection = document.querySelector<HTMLElement>("[data-recent]")!;
  const recentList = document.querySelector<HTMLElement>("[data-recent-list]")!;
  const suggestionsSection = document.querySelector<HTMLElement>("[data-suggestions]")!;
  const suggestionsList = document.querySelector<HTMLElement>("[data-suggestions-list]")!;
  let timer: number | undefined;
  let controller: AbortController | null = null;
  let suggestionsFetched = false;

  // The empty state: recent searches and what is popular right now, alternating
  // movie and series. Explore's response is cached, so this is fast.
  async function fetchSuggestions(): Promise<void> {
    if (suggestionsFetched) return;
    suggestionsFetched = true;
    try {
      const res = await fetch("/api/proxy/mobile/explore", { credentials: "same-origin" });
      if (!res.ok) return;
      const d = (await res.json()) as { popular_movies?: TitleHit[]; popular_series?: TitleHit[] };
      const m = d.popular_movies ?? [], s = d.popular_series ?? [];
      const mixed: TitleHit[] = [];
      for (let i = 0; mixed.length < MAX_SUGGESTIONS && (i < m.length || i < s.length); i++) {
        if (m[i]) mixed.push(m[i]);
        if (s[i] && mixed.length < MAX_SUGGESTIONS) mixed.push(s[i]);
      }
      suggestionsList.replaceChildren(...mixed.map((hit, i) => {
        const li = titleRow(hit);
        li.querySelector("a")!.prepend(el("span", "nr", String(i + 1)));
        return li;
      }));
      showRecent();
    } catch {
      /* The suggestions are only a help; search works anyway. */
    }
  }

  function showRecent(): void {
    const r = recent();
    const empty = !field!.value.trim();
    suggestionsSection.hidden = !empty || suggestionsList.childElementCount === 0;
    recentSection.hidden = !empty || r.length === 0;
    recentList.replaceChildren(...r.map((q) => {
      const li = el("li");
      const b = el("button", "", q);
      b.type = "button";
      b.onclick = () => { field!.value = q; void search(q, true); };
      li.append(b);
      return li;
    }));
  }

  async function search(q: string, save: boolean): Promise<void> {
    q = q.trim();
    showRecent();
    controller?.abort();
    if (q.length < 2) {
      results.replaceChildren();
      message.textContent = "";
      return;
    }
    controller = new AbortController();
    try {
      const res = await fetch(`/api/proxy/mobile/search?q=${encodeURIComponent(q)}`, { signal: controller.signal, credentials: "same-origin" });
      if (!res.ok) throw new Error(String(res.status));
      const d = (await res.json()) as { titles: TitleHit[]; people: PersonHit[]; people_first?: boolean };
      showResults(results, d.titles, d.people, !!d.people_first);
      message.textContent = d.titles.length + d.people.length ? "" : t("shelf.search.noHits", { q });
      if (save) saveRecent(q);
    } catch (e) {
      if ((e as Error).name === "AbortError") return;
      message.textContent = t("shelf.search.error");
    }
  }

  field.addEventListener("input", () => {
    clearTimeout(timer);
    timer = window.setTimeout(() => void search(field.value, false), 250);
  });
  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      clearTimeout(timer);
      void search(field.value, true);
      field.blur();
    }
  });
  // Opening a result counts as a search worth saving.
  results.addEventListener("click", () => {
    const q = field.value.trim();
    if (q.length >= 2) saveRecent(q);
  });
  document.querySelector("[data-clear]")?.addEventListener("click", () => {
    localStorage.removeItem(KEY);
    showRecent();
  });
  document.querySelector<HTMLAnchorElement>("[data-cancel]")?.addEventListener("click", (e) => {
    if (history.length > 1) {
      e.preventDefault();
      history.back();
    }
  });
  showRecent();
  void fetchSuggestions();
  field.focus();
}

document.addEventListener("astro:page-load", init);
