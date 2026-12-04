// Scrob Mobil – Att se: lägg till och ta bort från vilken sida som helst (T5, U1).
// Ett klick ändrar alla knappar för samma titel och visar Ångra (princip 6).
import { visaToast } from "./toast";

type Typ = "film" | "serie";

async function satt(typ: Typ, tmdb: number, pa: boolean): Promise<void> {
  const res = pa
    ? await fetch("/api/proxy/mobil/att-se", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ typ, tmdb_id: tmdb }),
        credentials: "same-origin",
      })
    : await fetch(`/api/proxy/mobil/att-se?typ=${typ}&tmdb_id=${tmdb}`, { method: "DELETE", credentials: "same-origin" });
  if (!res.ok) throw new Error(String(res.status));
}

function knappar(typ: string, tmdb: string): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>(`[data-att-se][data-typ="${typ}"][data-tmdb="${tmdb}"]`)];
}

function visa(typ: string, tmdb: string, pa: boolean): void {
  for (const b of knappar(typ, tmdb)) b.setAttribute("aria-pressed", String(pa));
  // Andra delar av sidan (affischer i Hyllan, snabbmenyn) lyssnar på detta.
  document.dispatchEvent(new CustomEvent("mobil:att-se", { detail: { typ, tmdb, pa } }));
}

async function vaxla(knapp: HTMLButtonElement): Promise<void> {
  const typ = knapp.dataset.typ as Typ;
  const tmdb = knapp.dataset.tmdb!;
  const namn = knapp.dataset.namn ?? "";
  const pa = knapp.getAttribute("aria-pressed") !== "true";
  const alla = knappar(typ, tmdb);
  alla.forEach((b) => (b.disabled = true));
  visa(typ, tmdb, pa);
  try {
    await satt(typ, Number(tmdb), pa);
  } catch {
    visa(typ, tmdb, !pa);
    visaToast(pa ? "Det gick inte att lägga i Att se. Försök igen." : "Det gick inte att ta bort från Att se.");
    return;
  } finally {
    alla.forEach((b) => (b.disabled = false));
  }
  visaToast(pa ? `${namn} ligger i Att se` : `${namn} togs bort från Att se`, async () => {
    try {
      await satt(typ, Number(tmdb), !pa);
      visa(typ, tmdb, !pa);
    } catch {
      visaToast("Det gick inte att ångra.");
    }
  });
}

document.addEventListener("click", (e) => {
  const knapp = (e.target as Element).closest<HTMLButtonElement>("[data-att-se]");
  if (knapp && !knapp.disabled) void vaxla(knapp);
});
