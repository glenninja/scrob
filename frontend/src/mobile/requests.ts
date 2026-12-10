// Scrob Mobile – requests to Radarr and Sonarr (B1–B3). Replaces Seerr.
// Buttons with data-request open the panel. The status (Begärd, Väntar på release,
// Hämtas 42 %) is fetched once the page is shown and refreshed while something downloads.
import "./dragPanel";
import { showToast } from "./toast";
import { currentLang, t } from "./i18n";
import type { RequestPanel, RequestStatus, SeasonChoice } from "./api";

const REFRESH_MS = 15_000;

function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let text = "";
    try {
      text = (await res.json()).detail ?? "";
    } catch { /* nothing */ }
    throw new Error(typeof text === "string" && text ? text : String(res.status));
  }
  return res.json();
}

// ── The buttons' label (B3) ──────────────────────────────────────────────────

export function label(s: RequestStatus, empty = t("common.request.request"), waiting = t("common.request.waiting")): string {
  switch (s.stage) {
    case "requested": return t("common.request.requested");
    case "waiting": return waiting;
    case "downloading": return s.percent != null ? t("common.request.downloadingPercent", { percent: s.percent }) : t("common.request.downloading");
    case "downloaded": return t("common.request.downloaded");
    default: return empty;
  }
}

function stateText(s: RequestStatus, service: string): string {
  switch (s.stage) {
    case "requested": return t("common.request.stateRequested", { service });
    case "waiting": return t("common.request.stateWaiting", { service });
    case "downloading": return t("common.request.stateDownloading", {
      percent: s.percent ?? 0,
      left: s.time_left ? t("common.request.stateTimeLeft", { time: esc(s.time_left) }) : "",
    });
    case "downloaded": return service === "Sonarr"
      ? t("common.request.stateDownloadedSeries")
      : t("common.request.stateDownloadedMovie");
    default: return "";
  }
}

function buttons(type: string, tmdb: string): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>(`[data-request][data-type="${type}"][data-tmdb="${tmdb}"]`)];
}

function show(type: string, tmdb: string, s: RequestStatus): void {
  for (const k of buttons(type, tmdb)) {
    // A series where everything requested is downloaded can still get more seasons.
    if (s.stage === "downloaded" && type === "series") {
      k.dataset.stage = "none";
      const lbl = k.querySelector<HTMLElement>("[data-label]");
      if (lbl) lbl.textContent = k.dataset.emptyLabel ?? t("common.request.request");
      continue;
    }
    k.dataset.stage = s.stage;
    k.style.setProperty("--pct", String(s.percent ?? 0));
    const lbl = k.querySelector<HTMLElement>("[data-label]");
    if (lbl) lbl.textContent = label(s, k.dataset.emptyLabel, k.dataset.waitingLabel);
  }
  document.dispatchEvent(new CustomEvent("mobile:request", { detail: { type, tmdb, status: s } }));
}

const timers = new Map<string, number>();

async function refresh(type: string, tmdb: string): Promise<void> {
  const key = `${type}:${tmdb}`;
  clearTimeout(timers.get(key));
  try {
    const res = await json<{ configured: boolean; status: RequestStatus }>(
      await fetch(`/api/proxy/mobile/requests/${type}/${tmdb}/status`, { credentials: "same-origin" }),
    );
    if (!res.configured || !buttons(type, tmdb).length) return;
    show(type, tmdb, res.status);
    if (res.status.stage === "downloading" || res.status.stage === "requested") {
      timers.set(key, window.setTimeout(() => {
        if (document.visibilityState === "visible") void refresh(type, tmdb);
      }, REFRESH_MS));
    }
  } catch {
    /* The status is a bonus; the button works anyway. */
  }
}

// ── The panel (B1, B2) ───────────────────────────────────────────────────────

async function fetchPanel(type: string, tmdb: string): Promise<RequestPanel> {
  return json(await fetch(`/api/proxy/mobile/requests/${type}/${tmdb}`, { credentials: "same-origin" }));
}

/** Removes the request in Radarr/Sonarr and shows the buttons as not requested. */
async function remove(type: string, tmdb: string): Promise<void> {
  await json(await fetch(`/api/proxy/mobile/requests/${type}/${tmdb}`, { method: "DELETE", credentials: "same-origin" }));
  show(type, tmdb, { stage: "none" });
}

async function sendRequest(
  type: string, tmdb: string,
  choice: { profile: number | null; root_folder: string | null; seasons?: SeasonChoice; selected?: number[] },
): Promise<{ created: boolean; status: RequestStatus }> {
  return json(await fetch("/api/proxy/mobile/requests", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({ type, tmdb_id: Number(tmdb), seasons: "all", selected: [], ...choice }),
  }));
}

/**
 * A request from the For You stack (swipe up). A movie is requested at once with the same quality and
 * folder as last time. A series, or a movie with no saved choice, opens the panel.
 * Resolves true when the request has gone out and false when it was cancelled or failed.
 */
export async function requestFromStack(type: string, tmdb: string, name: string): Promise<boolean> {
  if (type === "movie") {
    try {
      const d = await fetchPanel(type, tmdb);
      const f = d.defaults;
      if (d.configured && !d.exists && f?.profile != null && f.root_folder) {
        const res = await sendRequest(type, tmdb, { profile: f.profile, root_folder: f.root_folder });
        const profile = d.profiles?.find((p) => p.id === f.profile)?.name;
        show(type, tmdb, res.status);
        showToast(profile ? t("common.request.doneIn", { name, profile }) : t("common.request.done", { name }));
        return true;
      }
    } catch (e) {
      showToast(t("common.request.failed", { error: (e as Error).message }));
      return false;
    }
  }
  return new Promise((resolve) => void openPanel(type, tmdb, name, resolve));
}

/** Undo a request from the stack. Resolves false if it could not be undone (for example already downloading). */
export async function undoRequest(type: string, tmdb: string, name: string): Promise<boolean> {
  try {
    await remove(type, tmdb);
    return true;
  } catch (e) {
    showToast(t("common.request.undoFailed", { name, error: (e as Error).message }));
    return false;
  }
}

interface PanelState {
  type: string;
  tmdb: string;
  name: string;
  data: RequestPanel | null;
  profile: number | null;
  rootFolder: string | null;
  seasons: SeasonChoice;
  selected: Set<number>;
  /** Called once: true when the request has gone out, false when the panel closes without a request. */
  done?: (ok: boolean) => void;
}
let state: PanelState | null = null;

function finish(s: PanelState | null, ok: boolean): void {
  const f = s?.done;
  if (!s || !f) return;
  s.done = undefined;
  f(ok);
}

const panel = () => document.querySelector<HTMLDialogElement>("[data-request-panel]");

function freeText(gb: number): string {
  if (gb < 1000) return `${gb} GB`;
  const tb = (gb / 1000).toFixed(1);
  return `${currentLang() === "en" ? tb : tb.replace(".", ",")} TB`;
}

/** The line under the season's number: Klar or Begärd when it is monitored, otherwise the episode count. */
function seasonSubtitle(s: NonNullable<RequestPanel["seasons"]>[number]): string {
  if (s.monitored) return s.episodes && s.files >= s.episodes ? t("common.request.seasonDone") : t("common.request.requested");
  return s.episodes ? t("common.request.episodesShort", { count: s.episodes }) : "";
}

function render(): void {
  const p = panel();
  if (!p || !state) return;
  const body = p.querySelector<HTMLElement>("[data-request-body]")!;
  const submit = p.querySelector<HTMLButtonElement>("[data-request-submit]")!;
  const d = state.data;
  if (!d) {
    body.innerHTML = `<p class="b-empty">${t("common.loading")}</p>`;
    submit.disabled = true;
    return;
  }
  if (!d.configured) {
    const link = `<a href="/connections" data-astro-reload>${t("common.request.connections")}</a>`;
    body.innerHTML = `<p class="b-error">${t("common.request.notConfigured", { service: d.service, link })}</p>`;
    submit.disabled = true;
    return;
  }
  const parts: string[] = [];
  const stateHtml = d.status ? stateText(d.status, d.service) : "";
  if (stateHtml) parts.push(`<p class="b-state">${stateHtml}</p>`);

  const profiles = d.profiles ?? [];
  parts.push(`<p class="b-heading" id="b-quality">${t("common.request.quality")}</p><div class="b-choices" role="group" aria-labelledby="b-quality">`);
  for (const pr of profiles) {
    parts.push(`<button type="button" data-profile="${pr.id}" aria-pressed="${pr.id === state.profile}">${esc(pr.name)}</button>`);
  }
  parts.push("</div>");

  const folders = d.root_folders ?? [];
  if (folders.length > 1) {
    parts.push(`<p class="b-heading" id="b-folder">${t("common.request.folder")}</p><div class="b-choices" role="group" aria-labelledby="b-folder">`);
    for (const m of folders) {
      const free = m.free_gb != null ? `<small>${t("common.request.free", { size: freeText(m.free_gb) })}</small>` : "";
      parts.push(`<button type="button" data-root-folder="${esc(m.path)}" aria-pressed="${m.path === state.rootFolder}">${esc(m.path)}${free}</button>`);
    }
    parts.push("</div>");
  }

  if (state.type === "series") {
    const s = d.seasons ?? [];
    parts.push(`<p class="b-heading" id="b-seasons-label">${t("common.request.seasons")}</p><div class="b-choices" role="group" aria-labelledby="b-seasons-label">`);
    for (const [v, text] of [["all", t("common.request.seasonsAll")], ["future", t("common.request.seasonsFuture")], ["selected", t("common.request.seasonsSelected")]] as const) {
      parts.push(`<button type="button" data-season-choice="${v}" aria-pressed="${state.seasons === v}">${text}</button>`);
    }
    parts.push("</div>");
    if (state.seasons === "selected" && s.length) {
      parts.push(`<div class="b-choices b-seasons" role="group" aria-label="${t("common.request.chooseSeasons")}">`);
      for (const x of s) {
        const sub = seasonSubtitle(x);
        const on = x.monitored || state.selected.has(x.number);
        parts.push(`<button type="button" data-season="${x.number}" aria-pressed="${on}"${x.monitored ? " disabled" : ""} aria-label="${t("common.request.seasonLabel", { season: x.number })}${sub ? `, ${sub}` : ""}">S${x.number}${sub ? `<small>${sub}</small>` : ""}</button>`);
      }
      parts.push("</div>");
    }
  }
  body.innerHTML = parts.join("");

  const newSeasons = state.type !== "series" || state.seasons !== "selected" || state.selected.size > 0;
  submit.disabled = state.profile == null || !state.rootFolder || !newSeasons;
  let buttonText = t("common.request.request");
  if (d.exists) buttonText = t(state.type === "series" ? "common.request.seasonsButton" : "common.request.searchAgain");
  submit.textContent = buttonText;
}

async function openPanel(type: string, tmdb: string, name: string, done?: (ok: boolean) => void): Promise<void> {
  const p = panel();
  if (!p) {
    done?.(false);
    return;
  }
  finish(state, false);
  state = { type, tmdb, name, data: null, profile: null, rootFolder: null, seasons: "all", selected: new Set(), done };
  if (!p.dataset.listening) {
    p.dataset.listening = "1";
    p.addEventListener("close", () => finish(state, false));
  }
  const mine = state;
  p.querySelector("[data-request-name]")!.textContent = mine.name || t("common.request.request");
  render();
  p.showModal();
  try {
    const d = await fetchPanel(mine.type, mine.tmdb);
    if (state !== mine) return;
    mine.data = d;
    mine.profile = d.defaults?.profile ?? null;
    mine.rootFolder = d.defaults?.root_folder ?? null;
    mine.seasons = d.defaults?.seasons ?? "all";
    render();
    if (d.status) show(mine.type, mine.tmdb, d.status);
  } catch (e) {
    if (state !== mine) return;
    p.querySelector("[data-request-body]")!.innerHTML =
      `<p class="b-error">${t("common.request.unreachable", { service: mine.type === "movie" ? "Radarr" : "Sonarr", error: esc((e as Error).message) })}</p>`;
  }
}

async function submit(p: HTMLDialogElement): Promise<void> {
  const s = state;
  if (!s?.data) return;
  const button = p.querySelector<HTMLButtonElement>("[data-request-submit]")!;
  button.disabled = true;
  button.textContent = t("common.request.sending");
  // From the For You stack the stack's own Undo button applies, so the toast only shows the message.
  const fromStack = !!s.done;
  try {
    const res = await sendRequest(s.type, s.tmdb, { profile: s.profile, root_folder: s.rootFolder, seasons: s.seasons, selected: [...s.selected] });
    finish(s, true);
    p.close();
    show(s.type, s.tmdb, res.status);
    if (fromStack) {
      showToast(t("common.request.done", { name: s.name }));
      return;
    }
    void refresh(s.type, s.tmdb);
    showToast(
      t("common.request.done", { name: s.name }),
      res.created ? async () => {
        try {
          await remove(s.type, s.tmdb);
          showToast(t("common.request.removed", { name: s.name }));
        } catch (e) {
          showToast(t("common.undoFailedWith", { error: (e as Error).message }));
        }
      } : undefined,
    );
  } catch (e) {
    render();
    showToast(t("common.request.failed", { error: (e as Error).message }));
  }
}

document.addEventListener("click", (e) => {
  const t = e.target as Element;
  const k = t.closest<HTMLElement>("[data-request]");
  if (k) {
    void openPanel(k.dataset.type!, k.dataset.tmdb!, k.dataset.name ?? "");
    return;
  }
  const p = t.closest<HTMLDialogElement>("[data-request-panel]");
  if (!p || !state) return;
  if (t === p) {
    p.close();
    return;
  }
  const b = t.closest<HTMLButtonElement>("button");
  if (!b || b.disabled) return;
  if (b.dataset.profile) state.profile = Number(b.dataset.profile);
  else if (b.dataset.rootFolder) state.rootFolder = b.dataset.rootFolder;
  else if (b.dataset.seasonChoice) state.seasons = b.dataset.seasonChoice as SeasonChoice;
  else if (b.dataset.season) {
    const n = Number(b.dataset.season);
    if (state.selected.has(n)) state.selected.delete(n);
    else state.selected.add(n);
  } else if (b.hasAttribute("data-request-submit")) {
    void submit(p);
    return;
  } else return;
  render();
});

document.addEventListener("astro:page-load", () => {
  const seen = new Set<string>();
  for (const k of document.querySelectorAll<HTMLElement>("[data-request]")) {
    if (!k.dataset.tmdb) continue; // the quick menu's button is filled in when the menu opens
    const key = `${k.dataset.type}:${k.dataset.tmdb}`;
    if (seen.has(key)) continue;
    seen.add(key);
    void refresh(k.dataset.type!, k.dataset.tmdb!);
  }
});

document.addEventListener("astro:before-swap", () => {
  for (const t of timers.values()) clearTimeout(t);
  timers.clear();
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  for (const key of timers.keys()) {
    const [type, tmdb] = key.split(":");
    void refresh(type, tmdb);
  }
});
