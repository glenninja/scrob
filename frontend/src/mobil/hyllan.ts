// Scrob Mobil – Hyllan i webbläsaren: filter och sortering (Y2).
// Valen sparas, så att Hyllan ser likadan ut nästa gång.
type Filter = "allt" | "film" | "serie" | "att-se";
type Sortering = "sett" | "tillagd" | "ao" | "betyg" | "ar" | "attse" | "imdb" | "rt" | "publik";
type AttSe = "alla" | "film" | "serie";
const NYCKEL = "mobil:hyllan";

// Sorteringen följer fliken. Under Att se finns inget sett eller betygsatt än, så där sorteras det på
// när det lades till, betyg från källorna jag valt att visa (Inställningar), utgivningsår och namn.
const SORT_ALLA: [Sortering, string][] = [
  ["sett", "Senast sedda"], ["tillagd", "Senast tillagda"], ["ao", "A–Ö"], ["betyg", "Mitt betyg"], ["ar", "Utgivningsår"],
];
const SORT_ATT_SE: [Sortering, string][] = [
  ["attse", "Senast tillagda"], ["imdb", "IMDb"], ["publik", "Publik (popcorn)"], ["rt", "Kritiker (tomat)"],
  ["ar", "Utgivningsår"], ["ao", "A–Ö"],
];
const tal = (v: string | undefined): number => (v === undefined || v === "" ? -1 : Number(v));

const TOMT: Record<Filter, string> = {
  allt: "Hyllan är tom. Det som finns i Jellyfin hamnar här.",
  film: "Inga filmer än.",
  serie: "Inga serier än.",
  "att-se": "Att se är tom. Håll inne på en affisch för att lägga till.",
};
// Under Att se, när jag begränsat till filmer eller serier.
const TOMT_ATTSE: Record<"film" | "serie", string> = {
  film: "Inga filmer i Att se.",
  serie: "Inga serier i Att se.",
};
const NAMN_ATTSE: Record<"film" | "serie", [string, string]> = {
  film: ["film i Att se", "filmer i Att se"], serie: ["serie i Att se", "serier i Att se"],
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
    // Högst först; det som saknar värde sist, och lika värden efter när det lades till i Att se.
    if ((s === "imdb" || s === "rt" || s === "publik" || s === "ar") && tal(A[s]) !== tal(B[s])) return tal(B[s]) - tal(A[s]);
    if (s === "attse" || s === "imdb" || s === "rt" || s === "publik") return (B.attseTillagd ?? "").localeCompare(A.attseTillagd ?? "");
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
  const undernav = document.querySelector<HTMLElement>("[data-undernav]")!;
  const attseKnappar = [...undernav.querySelectorAll<HTMLButtonElement>("[data-attse]")];
  const val = document.querySelector<HTMLSelectElement>("[data-sortering]")!;
  const antal = document.querySelector<HTMLElement>("[data-antal]")!;
  const tomt = document.querySelector<HTMLElement>("[data-tomt]")!;
  const sok = document.querySelector<HTMLInputElement>("[data-sok]")!;
  const ejBetyg = document.querySelector<HTMLButtonElement>("[data-ejbetyg]")!;
  const poster = [...vagg.querySelectorAll<HTMLElement>("[data-post]")];

  let lage: { filter: Filter; sortering: Sortering; sortAttse: Sortering; attse: AttSe; ejbetyg: boolean } = { filter: "allt", sortering: "sett", sortAttse: "attse", attse: "alla", ejbetyg: false };
  const kallor = (val.dataset.kallor ?? "imdb,rt,publik").split(",");
  try { lage = { ...lage, ...JSON.parse(localStorage.getItem(NYCKEL) || "{}") }; } catch { /* första gången */ }
  // Länken "Hela Att se" från Hem öppnar Hyllan med Att se vald.
  const begard = new URLSearchParams(location.search).get("visa");
  if (begard && begard in NAMN) lage.filter = begard as Filter;

  function visa(): void {
    const { filter } = lage;
    flikar.forEach((f) => f.setAttribute("aria-selected", String(f.dataset.filter === filter)));
    // Alternativen följer fliken; ett sparat val som inte finns där ersätts av första.
    const attSeFlik = filter === "att-se";
    const alternativ = attSeFlik ? SORT_ATT_SE.filter(([id]) => !["imdb", "rt", "publik"].includes(id) || kallor.includes(id)) : SORT_ALLA;
    const sparad = attSeFlik ? lage.sortAttse : lage.sortering;
    const sortering = alternativ.some(([id]) => id === sparad) ? sparad : alternativ[0][0];
    if (val.dataset.lage !== (attSeFlik ? "attse" : "alla")) {
      val.replaceChildren(...alternativ.map(([id, namn]) => new Option(namn, id)));
      val.dataset.lage = attSeFlik ? "attse" : "alla";
    }
    val.value = sortering;
    // Valet Alla / Filmer / Serier visas bara under Att se, med antal per val.
    undernav.hidden = filter !== "att-se";
    const attse: AttSe = ["alla", "film", "serie"].includes(lage.attse) ? lage.attse : "alla";
    // "Ej betygsatt" gäller sett men ännu obetygsatt, så det passar inte under Att se.
    ejBetyg.hidden = filter === "att-se";
    ejBetyg.setAttribute("aria-pressed", String(lage.ejbetyg));
    const fraga = sok.value.trim().toLocaleLowerCase("sv");
    const iAttSe = { alla: 0, film: 0, serie: 0 };
    let n = 0;
    for (const p of poster) {
      // En sedd film hör inte till Att se längre (samma regel som i backend).
      const attSe = p.querySelector<HTMLElement>("[data-snabb]")?.dataset.attSe === "1" && !(p.dataset.typ === "film" && p.dataset.sett);
      if (attSe) {
        iAttSe.alla++;
        if (p.dataset.typ === "film" || p.dataset.typ === "serie") iAttSe[p.dataset.typ]++;
      }
      const syns =
        filter === "att-se" ? attSe && (attse === "alla" || p.dataset.typ === attse) :
        filter === "allt" ? p.dataset.har === "1" :
        p.dataset.typ === filter && p.dataset.har === "1";
      const ejOk = filter === "att-se" || !lage.ejbetyg ||
        (!!p.dataset.sett && Number(p.querySelector<HTMLElement>("[data-snabb]")?.dataset.betyg ?? -1) < 0);
      const sokOk = !fraga || (p.dataset.titel ?? "").includes(fraga);
      p.hidden = !(syns && ejOk && sokOk);
      if (syns && ejOk && sokOk) n++;
    }
    vagg.append(...[...poster].sort(jamfor(sortering)));
    for (const k of attseKnappar) {
      const id = k.dataset.attse as AttSe;
      k.setAttribute("aria-pressed", String(id === attse));
      k.querySelector<HTMLElement>("[data-n]")!.textContent = String(iAttSe[id]);
    }
    const delmangd = filter === "att-se" && attse !== "alla" ? attse : null;
    const [en, flera] = delmangd ? NAMN_ATTSE[delmangd] : NAMN[filter];
    antal.textContent = `${n} ${n === 1 ? en : flera}`;
    tomt.hidden = n > 0;
    const filtrerat = !!fraga || (lage.ejbetyg && filter !== "att-se");
    tomt.textContent = filtrerat ? "Inget matchar." : delmangd ? TOMT_ATTSE[delmangd] : TOMT[filter];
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
  attseKnappar.forEach((k) => k.addEventListener("click", () => { lage.attse = k.dataset.attse as AttSe; visa(); }));
  sok.addEventListener("input", visa);
  ejBetyg.addEventListener("click", () => { lage.ejbetyg = !lage.ejbetyg; visa(); });
  val.addEventListener("change", () => {
    if (lage.filter === "att-se") lage.sortAttse = val.value as Sortering;
    else lage.sortering = val.value as Sortering;
    visa();
  });
  // Något som tas bort ur Att se försvinner inte direkt ur vyn, så Ångra känns rätt;
  // det sorteras om nästa gång man byter filter.
  visa();
}

document.addEventListener("astro:page-load", init);
