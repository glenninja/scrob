// Scrob Mobile – watchlist: add and remove from any page (T5, U1).
// One click changes every button for the same title and shows Undo (principle 6).
import { showToast } from "./toast";
import { t } from "./i18n";

type MediaKind = "movie" | "series";

async function setOnList(type: MediaKind, tmdb: number, on: boolean): Promise<void> {
  const res = on
    ? await fetch("/api/proxy/mobile/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type, tmdb_id: tmdb }),
        credentials: "same-origin",
      })
    : await fetch(`/api/proxy/mobile/watchlist?type=${type}&tmdb_id=${tmdb}`, { method: "DELETE", credentials: "same-origin" });
  if (!res.ok) throw new Error(String(res.status));
}

function buttons(type: string, tmdb: string): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>(`[data-watchlist][data-type="${type}"][data-tmdb="${tmdb}"]`)];
}

function show(type: string, tmdb: string, on: boolean): void {
  for (const b of buttons(type, tmdb)) b.setAttribute("aria-pressed", String(on));
  // Other parts of the page (posters on the Shelf, the quick menu) listen for this.
  document.dispatchEvent(new CustomEvent("mobile:watchlist", { detail: { type, tmdb, on } }));
}

async function toggle(button: HTMLButtonElement): Promise<void> {
  const type = button.dataset.type as MediaKind;
  const tmdb = button.dataset.tmdb!;
  const name = button.dataset.name ?? "";
  const on = button.getAttribute("aria-pressed") !== "true";
  const all = buttons(type, tmdb);
  all.forEach((b) => (b.disabled = true));
  show(type, tmdb, on);
  try {
    await setOnList(type, Number(tmdb), on);
  } catch {
    show(type, tmdb, !on);
    showToast(on ? t("common.watchlist.addFailed") : t("common.watchlist.removeFailed"));
    return;
  } finally {
    all.forEach((b) => (b.disabled = false));
  }
  showToast(on ? t("common.watchlist.added", { name }) : t("common.watchlist.removed", { name }), async () => {
    try {
      await setOnList(type, Number(tmdb), !on);
      show(type, tmdb, !on);
    } catch {
      showToast(t("common.undoFailed"));
    }
  });
}

document.addEventListener("click", (e) => {
  const button = (e.target as Element).closest<HTMLButtonElement>("[data-watchlist]");
  if (button && !button.disabled) void toggle(button);
});
