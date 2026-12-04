// Scrob Mobil – filtren i Utforska (U8, U10) och dolda förslag (U9).
// Valet sparas i telefonen. Ett kort syns om det matchar vald genre, inte är
// bortvalt och, med "Bara nytt för mig", varken är sett eller finns i Jellyfin.
import { GENRE_CHIPS } from "./genrer";

const NYCKEL = "mobil:utforska:filter";
type Lage = { chip: string | null; nytt: boolean };

export function syns(el: HTMLElement, lage: Lage): boolean {
  const k = el.matches("[data-snabb]") ? el : el.querySelector<HTMLElement>("[data-snabb]");
  if (el.dataset.bortvald === "1") return false;
  if (!k) return true;
  if (lage.nytt && (k.dataset.sett === "1" || k.dataset.har === "1")) return false;
  if (!lage.chip) return true;
  const chip = GENRE_CHIPS.find((c) => c.id === lage.chip);
  const genrer = (k.dataset.genrer ?? "").split(",").filter(Boolean).map(Number);
  return !chip || genrer.some((g) => (chip.genrer as readonly number[]).includes(g));
}

function init(): void {
  const grupp = document.querySelector<HTMLElement>("[data-chips]");
  if (!grupp || grupp.dataset.init) return;
  grupp.dataset.init = "1";
  const tomt = document.querySelector<HTMLElement>("[data-filter-tomt]")!;
  let lage: Lage = { chip: null, nytt: false };
  try { lage = { ...lage, ...JSON.parse(localStorage.getItem(NYCKEL) || "{}") }; } catch { /* första gången */ }

  function visa(): void {
    grupp.querySelectorAll<HTMLButtonElement>("[data-chip]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.chip === lage.chip)));
    grupp.querySelector("[data-chip-nytt]")!.setAttribute("aria-pressed", String(lage.nytt));
    let totalt = 0;
    document.querySelectorAll<HTMLElement>("[data-filtrerbar]").forEach((sek) => {
      let n = 0;
      sek.querySelectorAll<HTMLElement>(":scope .spar > li").forEach((li) => {
        const ja = syns(li, lage);
        li.hidden = !ja;
        if (ja) n++;
      });
      sek.hidden = n === 0 && sek.dataset.filtrerbar !== "alltid";
      totalt += n;
      sek.querySelector<HTMLElement>(".spar")?.scrollTo({ left: 0 });
    });
    tomt.hidden = totalt > 0 || (!lage.chip && !lage.nytt);
    localStorage.setItem(NYCKEL, JSON.stringify(lage));
  }

  grupp.addEventListener("click", (e) => {
    const b = (e.target as Element).closest<HTMLButtonElement>("button");
    if (!b) return;
    if (b.hasAttribute("data-chip-nytt")) lage.nytt = !lage.nytt;
    else lage.chip = lage.chip === b.dataset.chip ? null : b.dataset.chip ?? null;
    visa();
  });
  tomt.querySelector("[data-filter-rensa]")!.addEventListener("click", () => {
    lage = { chip: null, nytt: false };
    visa();
  });
  document.addEventListener("mobil:ej-intresserad", visa);
  visa();
}

document.addEventListener("astro:page-load", init);
