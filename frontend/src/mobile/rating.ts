// Scrob Mobile – the rating panel (R1, R4). Buttons with data-rating-button open it;
// the rating is saved at once and can be undone (principle 6).
import "./dragPanel";
import { showToast } from "./toast";
import { decimal } from "./format";
import { currentLang, t } from "./i18n";

interface Target { media_type: string; tmdb_id: number; season_number?: number }

async function send(method: "POST" | "DELETE", target: Target, rating?: number): Promise<void> {
  const res = method === "POST"
    ? await fetch("/api/proxy/ratings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...target, rating }),
        credentials: "same-origin",
      })
    : await fetch(`/api/proxy/ratings?${new URLSearchParams(Object.entries(target).map(([k, v]) => [k, String(v)]))}`, {
        method: "DELETE",
        credentials: "same-origin",
      });
  if (!res.ok) throw new Error(String(res.status));
}

/** Saves the rating, or removes it when rating is null. */
async function save(target: Target, rating: number | null): Promise<void> {
  if (rating == null) await send("DELETE", target);
  else await send("POST", target, rating);
}

function targetOf(mediaType: string, tmdb: string | undefined, season: string | undefined): Target {
  const target: Target = { media_type: mediaType, tmdb_id: Number(tmdb) };
  if (season) target.season_number = Number(season);
  return target;
}

const keyOf = (k: HTMLElement) => `${k.dataset.mediaType}:${k.dataset.tmdb}:${k.dataset.season ?? ""}`;

/** Update every button for the same title/season. */
function show(key: string, rating: number | null): void {
  const [mediaType, tmdb, season] = key.split(":");
  document.dispatchEvent(new CustomEvent("mobile:rating", { detail: { mediaType, tmdb, season: season || null, rating } }));
  for (const k of document.querySelectorAll<HTMLElement>("[data-rating-button]")) {
    if (keyOf(k) !== key) continue;
    const label = k.querySelector<HTMLElement>("[data-label]");
    if (rating == null) {
      delete k.dataset.current;
      if (label) label.textContent = k.dataset.emptyLabel ?? "";
      k.querySelector(".star")?.remove();
    } else {
      k.dataset.current = String(rating);
      if (label) label.textContent = `${k.dataset.setLabel ?? ""} ${decimal(rating, undefined, currentLang())}`.trim();
      if (!k.querySelector(".star")) {
        const s = document.createElement("span");
        s.className = "star";
        s.setAttribute("aria-hidden", "true");
        s.textContent = "★";
        // Astro scopes the style with an attribute; copy it from the label.
        for (const a of label?.getAttributeNames() ?? []) if (a.startsWith("data-astro-cid")) s.setAttribute(a, "");
        k.append(s);
      }
    }
  }
}

let active: HTMLElement | null = null;

function open(k: HTMLElement): void {
  const panel = document.querySelector<HTMLDialogElement>("[data-rating-panel]");
  if (!panel) return;
  active = k;
  panel.querySelector("[data-panel-name]")!.textContent = k.dataset.name ?? "";
  const current = k.dataset.current ? Number(k.dataset.current) : null;
  panel.querySelectorAll<HTMLButtonElement>("[data-panel-rating]").forEach((b) => {
    b.setAttribute("aria-pressed", String(current != null && Math.round(current) === Number(b.dataset.panelRating)));
    b.disabled = false;
  });
  panel.querySelector<HTMLElement>("[data-panel-remove]")!.hidden = current == null;
  panel.showModal();
}

/** Save a rating directly (the quick menu's numbers), with Undo. Returns false if it failed. */
export async function saveRating(
  title: { mediaType: string; tmdb: string; season?: string; name: string },
  rating: number | null,
  previous: number | null,
): Promise<boolean> {
  const target = targetOf(title.mediaType, title.tmdb, title.season);
  try {
    await save(target, rating);
  } catch {
    showToast(t("common.rating.saveFailed"));
    return false;
  }
  done(`${title.mediaType}:${title.tmdb}:${title.season ?? ""}`, target, title.name, rating, previous);
  return true;
}

function done(key: string, target: Target, name: string, rating: number | null, previous: number | null): void {
  show(key, rating);
  showToast(rating == null ? t("common.rating.removed", { name }) : t("common.rating.saved", { name, rating }), async () => {
    try {
      await save(target, previous);
      show(key, previous);
    } catch {
      showToast(t("common.rating.undoFailed"));
    }
  });
}

async function choose(panel: HTMLDialogElement, rating: number | null): Promise<void> {
  const k = active;
  if (!k) return;
  const target = targetOf(k.dataset.mediaType!, k.dataset.tmdb, k.dataset.season);
  const key = keyOf(k);
  const name = k.dataset.name ?? "";
  const previous = k.dataset.current ? Number(k.dataset.current) : null;
  panel.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = true));
  try {
    await save(target, rating);
  } catch {
    panel.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = false));
    showToast(t("common.rating.saveFailed"));
    return;
  }
  panel.close();
  done(key, target, name, rating, previous);
}

document.addEventListener("click", (e) => {
  const t = e.target as Element;
  const k = t.closest<HTMLElement>("[data-rating-button]");
  if (k) {
    open(k);
    return;
  }
  const panel = t.closest<HTMLDialogElement>("[data-rating-panel]");
  if (!panel) return;
  // A tap outside the panel (on the backdrop) closes it.
  if (t === panel) {
    panel.close();
    return;
  }
  const b = t.closest<HTMLButtonElement>("[data-panel-rating]");
  if (b) void choose(panel, Number(b.dataset.panelRating));
  else if (t.closest("[data-panel-remove]")) void choose(panel, null);
});
