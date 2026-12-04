// Scrob Mobil – "Inte intresserad" (U9): döljer ett förslag och ger färre liknande.
// Kan ångras. Backend sparar valet i user_settings.preferences.
import { visaToast } from "./toast";

function kort(typ: string, tmdb: string): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(`[data-snabb][data-ej="1"][data-typ="${typ}"][data-tmdb="${tmdb}"]`)]
    .map((el) => el.closest<HTMLElement>("li") ?? el);
}

function markera(typ: string, tmdb: string, bort: boolean): void {
  for (const el of kort(typ, tmdb)) {
    if (bort) el.dataset.bortvald = "1"; else delete el.dataset.bortvald;
  }
  document.dispatchEvent(new CustomEvent("mobil:ej-intresserad", { detail: { typ, tmdb, bort } }));
}

async function anropa(typ: string, tmdb: string, genrer: number[], bort: boolean): Promise<boolean> {
  try {
    const r = bort
      ? await fetch("/api/proxy/mobil/ej-intresserad", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ typ, tmdb_id: Number(tmdb), genrer }),
        })
      : await fetch(`/api/proxy/mobil/ej-intresserad?typ=${typ}&tmdb_id=${tmdb}`, { method: "DELETE", credentials: "same-origin" });
    return r.ok;
  } catch {
    return false;
  }
}

document.addEventListener("click", async (e) => {
  const knapp = (e.target as Element).closest<HTMLButtonElement>("[data-snabb-ej]");
  if (!knapp) return;
  const { typ = "", tmdb = "", namn = "" } = knapp.dataset;
  const genrer = (knapp.dataset.genrer ?? "").split(",").filter(Boolean).map(Number);
  markera(typ, tmdb, true);
  if (!(await anropa(typ, tmdb, genrer, true))) {
    markera(typ, tmdb, false);
    visaToast("Det gick inte att spara. Försök igen.");
    return;
  }
  visaToast(`${namn} visas inte mer`, async () => {
    markera(typ, tmdb, false);
    if (!(await anropa(typ, tmdb, genrer, false))) {
      markera(typ, tmdb, true);
      visaToast("Det gick inte att ångra. Försök igen.");
    }
  });
});
