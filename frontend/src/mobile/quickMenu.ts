// Scrob Mobile – a long press on a poster opens the quick menu (Y4).
// A poster takes part if it has data-quick (type, tmdb, name, possibly rating and watchlist).
// The menu first shows what the poster knows and then fetches the title's state
// (/mobile/menu): watchlist, rating, whether it is watched, Jellyfin and Radarr/Sonarr.
// The choices follow the state: Begär, Sök igen nu, Ångra begäran, Ta bort (from the NAS)
// (with confirmation), rating for what I have watched, Att se and Inte intresserad.
import "./dragPanel";
import { saveRating } from "./rating";
import { showToast } from "./toast";
import { currentLang, t } from "./i18n";

const WAIT_MS = 450;
const MOVE_PX = 10;

let timer: number | undefined;
let start: { x: number; y: number } | null = null;
let triggered = false;
let swallowUntil = 0; // clicks up to this time belong to the long press

interface ArrState {
  service: string;
  reachable: boolean;
  can_change: boolean;
  exists?: boolean;
  status?: { stage: string; percent?: number | null; time_left?: string | null };
  has_files?: boolean;
  missing_seasons?: number[];
}
interface MenuState {
  in_watchlist: boolean;
  my_rating: number | null;
  watched: boolean;
  in_jellyfin: boolean;
  seasons: { number: number; my_rating: number | null }[];
  arr: ArrState | null;
}

/** The title the menu currently applies to, so that answers for an earlier poster are ignored. */
let current: { el: HTMLElement; type: string; tmdb: string; name: string; state: MenuState | null } | null = null;

const CHIP: Record<string, string> = {
  check: '<path d="M5 12.5 10 17.5 19 7"/>',
  clock: '<circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/>',
  arrow: '<path d="M12 5v12M6 12l6 6 6-6"/>',
  missing: '<circle cx="12" cy="12" r="8"/><path d="M12 8v5M12 16h.01"/>',
};

type Chip = { text: string; icon: keyof typeof CHIP; tone?: "ok" | "danger" | "active"; percent?: number | null; timeLeft?: string | null };

/** The title is in Jellyfin (or is downloaded and on its way there). */
export function inJellyfin(m: MenuState): boolean {
  const a = m.arr;
  return Boolean(m.in_jellyfin || a?.has_files || a?.status?.stage === "downloaded");
}

/**
 * The chip in the header, from what the server answered. It is only shown when the state says something
 * new: that a title is missing is clear from the Begär choice, and I Jellyfin is a check mark on
 * the poster, same as in the grids.
 */
export function chipFor(m: MenuState): Chip | null {
  const a = m.arr;
  const s = a?.status;
  if (s?.stage === "downloading") return { text: t("common.quick.chipDownloading", { percent: s.percent ?? 0 }), icon: "arrow", tone: "active", percent: s.percent ?? 0, timeLeft: s.time_left };
  if (inJellyfin(m)) return null;
  if (s?.stage === "waiting") return { text: t("common.quick.chipWaiting"), icon: "clock" };
  if (s?.stage === "requested") return { text: t("common.quick.chipSearching"), icon: "clock" };
  if (a && !a.reachable) return { text: t("common.quick.chipUnreachable", { service: a.service }), icon: "missing", tone: "danger" };
  return null;
}

/** The state before the server has answered: what the poster's corner icon already shows. */
function stateFromPoster(el: HTMLElement): string {
  return el.querySelector<HTMLElement>("[data-state]")?.dataset.state ?? (el.dataset.inJellyfin === "1" ? "jellyfin" : "");
}

function chipFromPoster(state: string): Chip | null {
  if (state === "requested") return { text: t("common.request.requested"), icon: "clock" };
  if (state === "downloading") return { text: t("common.request.downloading"), icon: "arrow", tone: "active" };
  return null;
}

function showChip(menu: HTMLElement, c: Chip | null, jellyfin: boolean, loading = false): void {
  const thumb = menu.querySelector<HTMLElement>("[data-quick-thumb]")!;
  thumb.toggleAttribute("data-jellyfin", jellyfin);
  // Without a poster there is no check mark to set, so it is spelled out instead.
  if (jellyfin && thumb.hidden) c = { text: t("common.status.jellyfin"), icon: "check", tone: "ok" };
  const chip = menu.querySelector<HTMLElement>("[data-quick-chip]")!;
  chip.hidden = !c;
  const bar = menu.querySelector<HTMLElement>("[data-quick-bar]")!;
  bar.hidden = c?.percent == null;
  if (!c) return;
  chip.querySelector("[data-chip-icon]")!.innerHTML = CHIP[c.icon];
  chip.querySelector("[data-chip-text]")!.textContent = c.text;
  if (c.tone) chip.dataset.tone = c.tone; else delete chip.dataset.tone;
  chip.setAttribute("aria-busy", loading ? "true" : "false");
  bar.querySelector<HTMLElement>("[data-bar-fill]")!.style.width = `${c.percent ?? 0}%`;
  bar.querySelector("[data-bar-remaining]")!.textContent = c.timeLeft ? t("common.timeLeft", { time: c.timeLeft }) : "";
}

/** A rating as text: a decimal comma in Swedish, a point in English. */
const number = (v: number) => (currentLang() === "en" ? String(v) : String(v).replace(".", ","));

const q = <T extends Element = HTMLButtonElement>(menu: Element, sel: string) => menu.querySelector<T>(sel)!;

function showNumbers(menu: HTMLElement, rating: number | null): void {
  menu.querySelectorAll<HTMLButtonElement>("[data-quick-rate]").forEach((b) => {
    b.setAttribute("aria-pressed", String(rating != null && Math.round(rating) === Number(b.dataset.quickRate)));
  });
}

/** Show the choices that fit the state. Without an answer from the server only Att se (and Inte intresserad) shows. */
function showChoices(menu: HTMLElement, type: string, m: MenuState | null): void {
  const a = m?.arr ?? null;
  const stage = a?.status?.stage;
  const canChange = !!(a?.reachable && a.can_change);
  const inLibrary = !!(m?.in_jellyfin || a?.has_files);

  const request = q(menu, "[data-quick-request]");
  const missing = a?.missing_seasons ?? [];
  const newRequest = canChange && !a!.exists && !inLibrary;
  const moreSeasons = canChange && type === "series" && !!a!.exists && missing.length > 0 && stage !== "downloading";
  request.hidden = !(newRequest || moreSeasons);
  let empty = t("common.request.request");
  if (moreSeasons) empty = missing.length === 1 ? t("common.request.season", { season: missing[0] }) : t("common.request.moreSeasons");
  request.dataset.emptyLabel = empty;
  request.dataset.stage = "none";
  q(request, "[data-label]").textContent = empty;

  const search = q(menu, "[data-quick-search]");
  search.hidden = !(canChange && a!.exists && (stage === "requested" || stage === "waiting"));
  search.disabled = false;
  q(menu, "[data-search-sub]").textContent = a ? t("common.quick.searchSub", { service: a.service }) : "";

  const undo = q(menu, "[data-quick-undo]");
  undo.hidden = !(canChange && a!.exists && !a!.has_files && stage !== "downloading" && stage !== "downloaded");
  undo.disabled = false;
  q(menu, "[data-undo-sub]").textContent = a ? t("common.quick.undoSub", { service: a.service }) : "";

  q(menu, "[data-quick-remove]").hidden = !(canChange && a!.has_files);

  const numbers = q<HTMLElement>(menu, "[data-quick-rating-row]");
  numbers.hidden = !(type === "movie" && m?.watched);
  showNumbers(menu, m?.my_rating ?? null);

  const seasonBox = q<HTMLElement>(menu, "[data-quick-seasons]");
  const list = q<HTMLElement>(menu, "[data-quick-season-list]");
  list.replaceChildren();
  for (const s of type === "series" ? m?.seasons ?? [] : []) {
    const b = document.createElement("button");
    b.type = "button";
    b.dataset.ratingButton = "";
    b.dataset.mediaType = "series";
    b.dataset.tmdb = current?.tmdb ?? "";
    b.dataset.season = String(s.number);
    b.dataset.name = t("common.quick.seasonName", { name: current?.name ?? "", season: s.number });
    b.dataset.emptyLabel = t("common.quick.seasonEmpty", { season: s.number });
    b.dataset.setLabel = t("common.quick.seasonSet", { season: s.number });
    if (s.my_rating != null) b.dataset.current = String(s.my_rating);
    const lbl = document.createElement("span");
    lbl.dataset.label = "";
    lbl.textContent = s.my_rating != null ? `${b.dataset.setLabel} ${number(s.my_rating)}` : b.dataset.emptyLabel;
    b.append(lbl);
    b.setAttribute("aria-label", s.my_rating != null ? t("common.quick.seasonRated", { season: s.number, rating: s.my_rating }) : t("common.quick.seasonRate", { season: s.number }));
    list.append(b);
  }
  seasonBox.hidden = list.childElementCount === 0;
}

function showView(menu: HTMLElement, view: "choices" | "confirm"): void {
  menu.querySelectorAll<HTMLElement>("[data-quick-view]").forEach((v) => (v.hidden = v.dataset.quickView !== view));
}

async function fetchState(menu: HTMLElement, type: string, tmdb: string): Promise<void> {
  const mine = current;
  try {
    const r = await fetch(`/api/proxy/mobile/menu/${type}/${tmdb}`, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    const state = (await r.json()) as MenuState;
    if (current !== mine || !mine) return; // the menu now applies to another poster
    mine.state = state;
    const d = mine.el.dataset;
    d.watchlist = state.in_watchlist ? "1" : "0";
    if (state.my_rating != null) d.rating = String(state.my_rating); else delete d.rating;
    q(menu, "[data-quick-watchlist]").setAttribute("aria-pressed", String(state.in_watchlist));
    showChip(menu, chipFor(state), inJellyfin(state));
    showChoices(menu, type, state);
  } catch {
    if (current !== mine) return;
    showChip(menu, { text: t("common.quick.stateFailed"), icon: "missing", tone: "danger" }, menu.querySelector("[data-quick-thumb]")!.hasAttribute("data-jellyfin"));
  }
}

function imageFor(el: HTMLElement): string | null {
  const img = el.querySelector("img") ?? el.closest("li, [data-quick-area]")?.querySelector("img");
  return img?.currentSrc || img?.getAttribute("src") || null;
}

function open(el: HTMLElement): void {
  const menu = document.querySelector<HTMLDialogElement>("[data-quick-menu]");
  if (!menu) return;
  const d = el.dataset;
  const type = d.type ?? "movie";
  const tmdb = d.tmdb ?? "";
  current = { el, type, tmdb, name: d.name ?? "", state: null };

  q(menu, "[data-quick-name]").textContent = d.name ?? "";
  q(menu, "[data-quick-subtitle]").textContent = d.subtitle ?? "";
  const src = imageFor(el);
  const thumb = q<HTMLElement>(menu, "[data-quick-thumb]");
  thumb.hidden = !src;
  if (src) q<HTMLImageElement>(menu, "[data-quick-image]").src = src;
  q<HTMLAnchorElement>(menu, "[data-quick-open]").href = el.dataset.href ?? el.closest("a")?.getAttribute("href") ?? "#";

  for (const sel of ["[data-quick-watchlist]", "[data-quick-not-interested]", "[data-quick-request]"]) {
    const b = q(menu, sel);
    b.dataset.type = type;
    b.dataset.tmdb = tmdb;
    b.dataset.name = d.name ?? "";
  }
  const watchlist = q(menu, "[data-quick-watchlist]");
  watchlist.hidden = !tmdb;
  watchlist.setAttribute("aria-pressed", d.watchlist === "1" ? "true" : "false");
  const notInterested = q(menu, "[data-quick-not-interested]");
  notInterested.hidden = d.canDismiss !== "1";
  notInterested.dataset.genres = d.genres ?? "";

  // What the poster knows is shown at once; the rest when the server has answered.
  const known: MenuState | null = d.rating ? { in_watchlist: d.watchlist === "1", my_rating: Number(d.rating), watched: true, in_jellyfin: false, seasons: [], arr: null } : null;
  showView(menu, "choices");
  const fromPoster = tmdb ? stateFromPoster(el) : "";
  showChip(menu, chipFromPoster(fromPoster), fromPoster === "jellyfin", true);
  showChoices(menu, type, known);

  window.getSelection()?.removeAllRanges();
  menu.showModal();
  navigator.vibrate?.(10);
  if (tmdb) void fetchState(menu, type, tmdb);
}

// ── The choices in the menu ──────────────────────────────────────────────────

async function call(method: string, url: string): Promise<void> {
  const r = await fetch(url, { method, credentials: "same-origin" });
  if (!r.ok) {
    let text = "";
    try { text = (await r.json()).detail ?? ""; } catch { /* nothing */ }
    throw new Error(typeof text === "string" && text ? text : String(r.status));
  }
}

/** Every poster on the page for a title. */
function posters(type: string, tmdb: string): NodeListOf<HTMLElement> {
  return document.querySelectorAll<HTMLElement>(`[data-quick][data-type="${type}"][data-tmdb="${tmdb}"]`);
}

/** After Undo/Remove: the posters' corner icons and request buttons no longer match. */
function forgetState(type: string, tmdb: string): void {
  for (const el of posters(type, tmdb)) {
    el.querySelectorAll(".status-icon").forEach((i) => i.remove());
    el.dataset.inJellyfin = "0";
  }
  document.dispatchEvent(new CustomEvent("mobile:request", { detail: { type, tmdb, status: { stage: "none" } } }));
}

document.addEventListener("click", async (e) => {
  const target = e.target as Element;
  const menu = target.closest<HTMLDialogElement>("[data-quick-menu]");
  if (!menu || !current) return;
  const { type, tmdb, name } = current;
  const service = current.state?.arr?.service ?? (type === "movie" ? "Radarr" : "Sonarr");

  // A tap on the backdrop, on the header or on a choice that opens something else closes the menu.
  if (target === menu || target.closest("[data-quick-open], [data-quick-watchlist], [data-quick-not-interested], [data-quick-request], [data-rating-button]")) {
    menu.close();
    return;
  }

  const number = target.closest<HTMLButtonElement>("[data-quick-rate]");
  if (number) {
    const rating = Number(number.dataset.quickRate);
    const previous = current.state?.my_rating ?? null;
    showNumbers(menu, rating);
    menu.close();
    if (!(await saveRating({ mediaType: "movie", tmdb, name }, rating, previous))) showNumbers(menu, previous);
    return;
  }

  const search = target.closest<HTMLButtonElement>("[data-quick-search]");
  if (search && !search.disabled) {
    search.disabled = true;
    try {
      await call("POST", `/api/proxy/mobile/menu/${type}/${tmdb}/search`);
      menu.close();
      showToast(t("common.quick.searching", { service, name }));
    } catch (err) {
      search.disabled = false;
      showToast(t("common.quick.searchFailed", { error: (err as Error).message }));
    }
    return;
  }

  const undo = target.closest<HTMLButtonElement>("[data-quick-undo]");
  if (undo && !undo.disabled) {
    undo.disabled = true;
    try {
      await call("DELETE", `/api/proxy/mobile/requests/${type}/${tmdb}`);
      menu.close();
      forgetState(type, tmdb);
      showToast(t("common.request.removed", { name }));
    } catch (err) {
      undo.disabled = false;
      showToast(t("common.undoFailedWith", { error: (err as Error).message }));
    }
    return;
  }

  if (target.closest("[data-quick-remove]")) {
    const what = t(type === "movie" ? "common.quick.removeWhatMovie" : "common.quick.removeWhatSeries");
    q(menu, "[data-confirm-question]").textContent = t("common.quick.removeQuestion", { name });
    q(menu, "[data-confirm-text]").textContent = t("common.quick.removeText", { what, service });
    q(menu, "[data-quick-remove-yes]").disabled = false;
    showView(menu, "confirm");
    q(menu, "[data-quick-remove-no]").focus();
    return;
  }
  if (target.closest("[data-quick-remove-no]")) {
    showView(menu, "choices");
    return;
  }
  const yes = target.closest<HTMLButtonElement>("[data-quick-remove-yes]");
  if (yes && !yes.disabled) {
    yes.disabled = true;
    yes.textContent = t("common.quick.removing");
    try {
      await call("DELETE", `/api/proxy/mobile/menu/${type}/${tmdb}/files`);
      menu.close();
      forgetState(type, tmdb);
      showToast(t("common.quick.removed", { name }));
    } catch (err) {
      yes.disabled = false;
      showToast(t("common.quick.removeFailed", { error: (err as Error).message }));
    } finally {
      yes.textContent = t("common.quick.remove");
    }
  }
});

// A request from the menu (or anywhere else) changes the state in an open menu.
document.addEventListener("mobile:request", (e) => {
  const { type, tmdb, status } = (e as CustomEvent).detail;
  const menu = document.querySelector<HTMLDialogElement>("[data-quick-menu]");
  if (!menu?.open || !current?.state?.arr || current.type !== type || current.tmdb !== tmdb) return;
  current.state.arr = { ...current.state.arr, exists: status.stage !== "none", status };
  showChip(menu, chipFor(current.state), inJellyfin(current.state));
  showChoices(menu, type, current.state);
});

function cancel(): void {
  clearTimeout(timer);
  start = null;
}

document.addEventListener("pointerdown", (e) => {
  // The title and the ratings under a poster (data-quick-area) belong to the poster.
  const target = e.target as Element;
  const el = target.closest<HTMLElement>("[data-quick]") ?? target.closest("[data-quick-area]")?.querySelector<HTMLElement>("[data-quick]") ?? null;
  triggered = false;
  if (!el || (e.pointerType === "mouse" && e.button !== 0)) return;
  start = { x: e.clientX, y: e.clientY };
  timer = window.setTimeout(() => {
    triggered = true;
    // A page can take over the long press (Featured in test mode plays the trailer fullscreen).
    if (!document.dispatchEvent(new CustomEvent("mobile:long-press", { cancelable: true, detail: { el } }))) return;
    open(el);
  }, WAIT_MS);
});
document.addEventListener("pointermove", (e) => {
  if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > MOVE_PX) cancel();
});
document.addEventListener("pointerup", () => {
  if (triggered) swallowUntil = performance.now() + 600;
  triggered = false;
  cancel();
});
document.addEventListener("pointercancel", cancel);
// Safari's own menu and text selection must not start on a poster.
const onPoster = (e: Event) => e.target instanceof Element && !!e.target.closest("[data-quick], [data-quick-area]");
document.addEventListener("contextmenu", (e) => { if (onPoster(e)) e.preventDefault(); });
// Selection is stopped outside fields (theme.css does the same for Safari).
document.addEventListener("selectstart", (e) => {
  // The selection can start in a text node; then the element around it applies.
  const t = e.target;
  let target: Element | null = null;
  if (t instanceof Element) target = t;
  else if (t instanceof Node) target = t.parentElement;
  if (!target?.closest("input, textarea, [contenteditable='true']")) e.preventDefault();
});
document.addEventListener("scroll", cancel, { passive: true, capture: true });
// The click that comes when the finger is lifted after a long press should neither open
// the title nor close the menu (it often lands on the menu's backdrop).
document.addEventListener("click", (e) => {
  if (triggered || performance.now() < swallowUntil) {
    e.preventDefault();
    e.stopPropagation();
    swallowUntil = 0;
  }
}, true);

// Keep the posters in step with what was changed (watchlist and rating), also via Undo.
document.addEventListener("mobile:watchlist", (e) => {
  const { type, tmdb, on } = (e as CustomEvent).detail;
  posters(type, tmdb).forEach((el) => (el.dataset.watchlist = on ? "1" : "0"));
});
document.addEventListener("mobile:rating", (e) => {
  const { mediaType, tmdb, season, rating } = (e as CustomEvent).detail;
  if (season) return;
  const type = mediaType === "movie" ? "movie" : "series";
  posters(type, tmdb).forEach((el) => {
    if (rating == null) delete el.dataset.rating; else el.dataset.rating = String(rating);
    const badge = el.querySelector<HTMLElement>("[data-badge]");
    if (badge) {
      badge.textContent = rating == null ? "" : String(rating);
      badge.hidden = rating == null;
    }
  });
});
