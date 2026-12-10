// Scrob Mobile – "Inte intresserad" (U9): hides a suggestion and gives fewer similar ones.
// Can be undone. The backend saves the choice in user_settings.preferences.
import { showToast } from "./toast";
import { t } from "./i18n";

function cards(type: string, tmdb: string): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(`[data-quick][data-can-dismiss="1"][data-type="${type}"][data-tmdb="${tmdb}"]`)]
    .map((el) => el.closest<HTMLElement>("li") ?? el);
}

function mark(type: string, tmdb: string, removed: boolean): void {
  for (const el of cards(type, tmdb)) {
    if (removed) el.dataset.dismissed = "1"; else delete el.dataset.dismissed;
  }
  document.dispatchEvent(new CustomEvent("mobile:not-interested", { detail: { type, tmdb, removed } }));
}

async function send(type: string, tmdb: string, genres: number[], removed: boolean): Promise<boolean> {
  try {
    const r = removed
      ? await fetch("/api/proxy/mobile/not-interested", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ type, tmdb_id: Number(tmdb), genres }),
        })
      : await fetch(`/api/proxy/mobile/not-interested?type=${type}&tmdb_id=${tmdb}`, { method: "DELETE", credentials: "same-origin" });
    return r.ok;
  } catch {
    return false;
  }
}

document.addEventListener("click", async (e) => {
  const button = (e.target as Element).closest<HTMLButtonElement>("[data-quick-not-interested]");
  if (!button) return;
  const { type = "", tmdb = "", name = "" } = button.dataset;
  const genres = (button.dataset.genres ?? "").split(",").filter(Boolean).map(Number);
  mark(type, tmdb, true);
  if (!(await send(type, tmdb, genres, true))) {
    mark(type, tmdb, false);
    showToast(t("common.saveFailed"));
    return;
  }
  showToast(t("common.notInterested.done", { name }), async () => {
    mark(type, tmdb, false);
    if (!(await send(type, tmdb, genres, false))) {
      mark(type, tmdb, true);
      showToast(t("common.undoFailedRetry"));
    }
  });
});
