// Scrob Mobil – Hyllan i webbläsaren: filter och sortering (Y2).
// Valen sparas, så att Hyllan ser likadan ut nästa gång.
type Filter = "allt" | "film" | "serie" | "att-se";
type Sortering = "sett" | "tillagd" | "ao" | "betyg";
const NYCKEL = "mobil:hyllan";

const TOMT: Record<Filter, string> = {
  allt: "Hyllan är tom. Det som finns i Jellyfin hamnar här.",
  film: "Inga filmer än.",
  serie: "Inga serier än.",
  "att-se": "Att se är tom. Håll inne på en affisch för att lägga till.",
};
const NAMN: Record<Filter, [string, string]> = {
  allt: ["titel", "titlar"], film: ["film", "filmer"], serie: ["serie", "serier"], "att-se": ["titel i Att se", "titlar i Att se"],
};

function jamfor(s: Sortering) {
  const sv = new Intl.Collator("sv");
  return (a: HTMLElement, b: HTMLElement): number => {
    const A = a.dataset, B = b.dataset;
    const betygA = Number(a.querySelector<HTMLElement>("[data-snabb]")?.dataset.betyg ?? -1);
    const betygB = Number(b.querySelector<HTMLElement>("[data-snabb]")?.dataset.betyg ?? -1);
    if (s === "ao") return sv.compare(A.titel ?? "", B.titel ?? "");
    if (s === "betyg" && betygA !== betygB) return betygB - betygA;
    if (s === "tillagd") return (B.tillagd ?? "").localeCompare(A.tillagd ?? "");
    // Senast sedda; det som aldrig setts sist, nyast tillagt först.
    return (B.sett || "0" + (B.tillagd ?? "")).localeCompare(A.sett || "0" + (A.tillagd ?? ""));
  };
}

function init(): void {
  const vagg = document.querySelector<HTMLElement>("[data-vagg]");
  if (!vagg || vagg.dataset.init) return;
  vagg.dataset.init = "1";
  const flikar = [...document.querySelectorAll<HTMLButtonElement>("[data-filter]")];
  const val = document.querySelector<HTMLSelectElement>("[data-sortering]")!;
  const antal = document.querySelector<HTMLElement>("[data-antal]")!;
  const tomt = document.querySelector<HTMLElement>("[data-tomt]")!;
  const poster = [...vagg.querySelectorAll<HTMLElement>("[data-post]")];

  let lage: { filter: Filter; sortering: Sortering } = { filter: "allt", sortering: "sett" };
  try { lage = { ...lage, ...JSON.parse(localStorage.getItem(NYCKEL) || "{}") }; } catch { /* första gången */ }
  // Länken "Hela Att se" från Hem öppnar Hyllan med Att se vald.
  const begard = new URLSearchParams(location.search).get("visa");
  if (begard && begard in NAMN) lage.filter = begard as Filter;

  function visa(): void {
    const { filter, sortering } = lage;
    flikar.forEach((f) => f.setAttribute("aria-selected", String(f.dataset.filter === filter)));
    val.value = sortering;
    let n = 0;
    for (const p of poster) {
      // En sedd film hör inte till Att se längre (samma regel som i backend).
      const attSe = p.querySelector<HTMLElement>("[data-snabb]")?.dataset.attSe === "1" && !(p.dataset.typ === "film" && p.dataset.sett);
      const syns =
        filter === "att-se" ? attSe :
        filter === "allt" ? p.dataset.har === "1" :
        p.dataset.typ === filter && p.dataset.har === "1";
      p.hidden = !syns;
      if (syns) n++;
    }
    vagg.append(...[...poster].sort(jamfor(sortering)));
    const [en, flera] = NAMN[filter];
    antal.textContent = `${n} ${n === 1 ? en : flera}`;
    tomt.hidden = n > 0;
    tomt.textContent = TOMT[filter];
    localStorage.setItem(NYCKEL, JSON.stringify(lage));
  }

  flikar.forEach((f, i) => {
    f.addEventListener("click", () => { lage.filter = f.dataset.filter as Filter; visa(); });
    f.addEventListener("keydown", (e) => {
      const steg = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
      if (!steg) return;
      const ny = flikar[(i + steg + flikar.length) % flikar.length];
      ny.focus();
      ny.click();
    });
  });
  val.addEventListener("change", () => { lage.sortering = val.value as Sortering; visa(); });
  // Något som tas bort ur Att se försvinner inte direkt ur vyn, så Ångra känns rätt;
  // det sorteras om nästa gång man byter filter.
  visa();
}

document.addEventListener("astro:page-load", init);
