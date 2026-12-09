// Scrob Mobil – betygspanelen (R1, R4). Knappar med data-betygsatt öppnar den;
// betyget sparas direkt och kan ångras (princip 6).
import "./drapanel";
import { visaToast } from "./toast";
import { decimal } from "./format";

interface Mal { media_type: string; tmdb_id: number; season_number?: number }

async function anropa(metod: "POST" | "DELETE", mal: Mal, betyg?: number): Promise<void> {
  const res = metod === "POST"
    ? await fetch("/api/proxy/ratings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...mal, rating: betyg }),
        credentials: "same-origin",
      })
    : await fetch(`/api/proxy/ratings?${new URLSearchParams(Object.entries(mal).map(([k, v]) => [k, String(v)]))}`, {
        method: "DELETE",
        credentials: "same-origin",
      });
  if (!res.ok) throw new Error(String(res.status));
}

/** Sparar betyget, eller tar bort det när betyg är null. */
async function spara(mal: Mal, betyg: number | null): Promise<void> {
  if (betyg == null) await anropa("DELETE", mal);
  else await anropa("POST", mal, betyg);
}

function malAv(mediaTyp: string, tmdb: string | undefined, sasong: string | undefined): Mal {
  const mal: Mal = { media_type: mediaTyp, tmdb_id: Number(tmdb) };
  if (sasong) mal.season_number = Number(sasong);
  return mal;
}

const nyckel = (k: HTMLElement) => `${k.dataset.mediaTyp}:${k.dataset.tmdb}:${k.dataset.sasong ?? ""}`;

/** Uppdatera alla knappar för samma titel/säsong. */
function visa(n: string, betyg: number | null): void {
  const [mediaTyp, tmdb, sasong] = n.split(":");
  document.dispatchEvent(new CustomEvent("mobil:betyg", { detail: { mediaTyp, tmdb, sasong: sasong || null, betyg } }));
  for (const k of document.querySelectorAll<HTMLElement>("[data-betygsatt]")) {
    if (nyckel(k) !== n) continue;
    const et = k.querySelector<HTMLElement>("[data-etikett]");
    if (betyg == null) {
      delete k.dataset.nuvarande;
      if (et) et.textContent = k.dataset.tom ?? "";
      k.querySelector(".stjarna")?.remove();
    } else {
      k.dataset.nuvarande = String(betyg);
      if (et) et.textContent = `${k.dataset.satt ?? ""} ${decimal(betyg)}`.trim();
      if (!k.querySelector(".stjarna")) {
        const s = document.createElement("span");
        s.className = "stjarna";
        s.setAttribute("aria-hidden", "true");
        s.textContent = "★";
        // Astro scopar stilen med ett attribut; kopiera det från etiketten.
        for (const a of et?.getAttributeNames() ?? []) if (a.startsWith("data-astro-cid")) s.setAttribute(a, "");
        k.append(s);
      }
    }
  }
}

let aktiv: HTMLElement | null = null;

function oppna(k: HTMLElement): void {
  const panel = document.querySelector<HTMLDialogElement>("[data-betygspanel]");
  if (!panel) return;
  aktiv = k;
  panel.querySelector("[data-panel-namn]")!.textContent = k.dataset.namn ?? "";
  const nu = k.dataset.nuvarande ? Number(k.dataset.nuvarande) : null;
  panel.querySelectorAll<HTMLButtonElement>("[data-panel-betyg]").forEach((b) => {
    b.setAttribute("aria-pressed", String(nu != null && Math.round(nu) === Number(b.dataset.panelBetyg)));
    b.disabled = false;
  });
  panel.querySelector<HTMLElement>("[data-panel-ta-bort]")!.hidden = nu == null;
  panel.showModal();
}

/** Spara ett betyg direkt (snabbmenyns siffror), med Ångra. Ger false om det inte gick. */
export async function sparaBetyg(
  t: { mediaTyp: string; tmdb: string; sasong?: string; namn: string },
  betyg: number | null,
  forra: number | null,
): Promise<boolean> {
  const mal = malAv(t.mediaTyp, t.tmdb, t.sasong);
  try {
    await spara(mal, betyg);
  } catch {
    visaToast("Betyget sparades inte. Försök igen.");
    return false;
  }
  klart(`${t.mediaTyp}:${t.tmdb}:${t.sasong ?? ""}`, mal, t.namn, betyg, forra);
  return true;
}

function klart(n: string, mal: Mal, namn: string, betyg: number | null, forra: number | null): void {
  visa(n, betyg);
  visaToast(betyg == null ? `Betyget för ${namn} togs bort` : `${namn} fick ${betyg}`, async () => {
    try {
      await spara(mal, forra);
      visa(n, forra);
    } catch {
      visaToast("Det gick inte att ångra betyget.");
    }
  });
}

async function valj(panel: HTMLDialogElement, betyg: number | null): Promise<void> {
  const k = aktiv;
  if (!k) return;
  const mal = malAv(k.dataset.mediaTyp!, k.dataset.tmdb, k.dataset.sasong);
  const n = nyckel(k);
  const namn = k.dataset.namn ?? "";
  const forra = k.dataset.nuvarande ? Number(k.dataset.nuvarande) : null;
  panel.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = true));
  try {
    await spara(mal, betyg);
  } catch {
    panel.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = false));
    visaToast("Betyget sparades inte. Försök igen.");
    return;
  }
  panel.close();
  klart(n, mal, namn, betyg, forra);
}

document.addEventListener("click", (e) => {
  const t = e.target as Element;
  const k = t.closest<HTMLElement>("[data-betygsatt]");
  if (k) {
    oppna(k);
    return;
  }
  const panel = t.closest<HTMLDialogElement>("[data-betygspanel]");
  if (!panel) return;
  // Ett tryck utanför panelen (på bakgrunden) stänger den.
  if (t === panel) {
    panel.close();
    return;
  }
  const b = t.closest<HTMLButtonElement>("[data-panel-betyg]");
  if (b) void valj(panel, Number(b.dataset.panelBetyg));
  else if (t.closest("[data-panel-ta-bort]")) void valj(panel, null);
});
