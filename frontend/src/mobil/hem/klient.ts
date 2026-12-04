// Scrob Mobil – Hem i webbläsaren: betyg, hoppa över, svep för att dölja och Ångra.
// Körs vid varje astro:page-load (ClientRouter) men gör bara något på Hem.
import { visaToast } from "../toast";

type Kropp = Record<string, unknown>;

async function anropa(metod: string, sokvag: string, kropp?: Kropp): Promise<void> {
  const res = await fetch(`/api/proxy${sokvag}`, {
    method: metod,
    headers: kropp ? { "Content-Type": "application/json" } : undefined,
    body: kropp ? JSON.stringify(kropp) : undefined,
    credentials: "same-origin",
  });
  if (!res.ok) throw new Error(`${metod} ${sokvag}: ${res.status}`);
}

function fragestrang(o: Record<string, unknown>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(o)) if (v !== null && v !== undefined) p.set(k, String(v));
  return p.toString();
}

const minskaRorelse = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const vanta = (ms: number) => new Promise((r) => setTimeout(r, minskaRorelse() ? 0 : ms));

// ── Nyss sett ────────────────────────────────────────────────────────────────

function initNyssSett(sektion: HTMLElement): void {
  const kort = [...sektion.querySelectorAll<HTMLElement>("[data-kort]")];
  const totalt = kort.length;
  const raknare = sektion.querySelector<HTMLElement>("[data-raknare]");
  let upptagen = false;

  const kvar = () => kort.filter((k) => !k.dataset.klar);

  function visaAktuellt(animera: boolean): void {
    const aktiv = kvar()[0];
    kort.forEach((k) => (k.hidden = k !== aktiv));
    if (raknare) {
      const gjorda = totalt - kvar().length;
      raknare.textContent = aktiv && totalt > 1 ? `${gjorda + 1} av ${totalt}` : "";
      raknare.hidden = !raknare.textContent;
    }
    if (!aktiv) {
      let klart = sektion.querySelector<HTMLElement>("[data-klart]");
      if (!klart) {
        klart = document.createElement("p");
        klart.dataset.klart = "";
        klart.className = "nyss-klart";
        klart.textContent = "Allt du sett den senaste veckan har betyg.";
        sektion.append(klart);
      }
      klart.hidden = false;
      return;
    }
    sektion.querySelector<HTMLElement>("[data-klart]")?.setAttribute("hidden", "");
    aktiv.querySelectorAll<HTMLButtonElement>("button").forEach((b) => {
      b.disabled = false;
      b.removeAttribute("aria-pressed");
    });
    if (animera) {
      aktiv.classList.remove("ut", "in");
      void aktiv.offsetWidth;
      aktiv.classList.add("in");
    }
  }

  async function lamna(k: HTMLElement): Promise<void> {
    k.classList.add("ut");
    await vanta(300);
    k.classList.remove("ut");
    k.dataset.klar = "1";
    visaAktuellt(true);
  }

  function aterstall(k: HTMLElement): void {
    delete k.dataset.klar;
    // Lägg tillbaka kortet först i kön.
    kort.splice(kort.indexOf(k), 1);
    kort.unshift(k);
    k.parentElement?.insertBefore(k, kort[1] ?? null);
    visaAktuellt(true);
  }

  sektion.addEventListener("click", async (e) => {
    const knapp = (e.target as Element).closest<HTMLButtonElement>("button");
    const k = knapp?.closest<HTMLElement>("[data-kort]");
    if (!knapp || !k || upptagen) return;
    const namn = k.dataset.namn ?? "";
    const mal = JSON.parse(k.dataset.betygFor ?? "{}") as Kropp;

    if (knapp.dataset.betyg) {
      const betyg = Number(knapp.dataset.betyg);
      upptagen = true;
      knapp.setAttribute("aria-pressed", "true");
      k.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = true));
      try {
        await anropa("POST", "/ratings", { ...mal, rating: betyg });
      } catch {
        upptagen = false;
        visaAktuellt(false);
        visaToast("Betyget sparades inte. Försök igen.");
        return;
      }
      await vanta(220);
      await lamna(k);
      upptagen = false;
      visaToast(`${namn} fick ${betyg}`, async () => {
        try {
          await anropa("DELETE", `/ratings?${fragestrang({
            media_type: mal.media_type,
            media_id: mal.media_type === "movie" ? mal.media_id : undefined,
            tmdb_id: mal.media_type === "movie" ? undefined : mal.tmdb_id,
            tvdb_id: mal.media_type === "movie" ? undefined : mal.tvdb_id,
            season_number: mal.season_number,
          })}`);
          aterstall(k);
        } catch {
          visaToast("Det gick inte att ångra betyget.");
        }
      });
      return;
    }

    if (knapp.hasAttribute("data-hoppa")) {
      const nyckel = k.dataset.nyckel!;
      upptagen = true;
      try {
        await anropa("POST", "/mobil/betygsko/hoppa", { nyckel });
      } catch {
        upptagen = false;
        visaToast("Det gick inte att hoppa över. Försök igen.");
        return;
      }
      await lamna(k);
      upptagen = false;
      visaToast(`Hoppade över ${namn}`, async () => {
        try {
          await anropa("DELETE", `/mobil/betygsko/hoppa?${fragestrang({ nyckel })}`);
          aterstall(k);
        } catch {
          visaToast("Det gick inte att ångra.");
        }
      });
    }
  });
}

// ── Fortsätt: svep åt vänster för att dölja ──────────────────────────────────

const GRANS = 0.35; // andel av radens bredd som räcker för att dölja

async function dolj(rad: HTMLElement): Promise<void> {
  const showId = Number(rad.dataset.showId);
  const namn = rad.dataset.namn ?? "";
  const over = rad.querySelector<HTMLElement>(".over")!;
  over.style.transform = "translateX(-100%)";
  try {
    await anropa("POST", "/history/next-up/hide", { show_id: showId });
  } catch {
    over.style.transform = "";
    visaToast("Serien kunde inte döljas. Försök igen.");
    return;
  }
  await vanta(200);
  rad.style.height = `${rad.offsetHeight}px`;
  void rad.offsetHeight;
  rad.classList.add("kollaps");
  rad.style.height = "0px";
  await vanta(260);
  rad.hidden = true;
  visaToast(`${namn} dold`, async () => {
    try {
      await anropa("DELETE", `/history/next-up/hide?${fragestrang({ show_id: showId })}`);
      rad.hidden = false;
      rad.classList.remove("kollaps");
      rad.style.height = "";
      over.style.transform = "";
    } catch {
      visaToast("Det gick inte att ångra.");
    }
  });
}

function initSvep(lista: HTMLElement): void {
  lista.querySelectorAll<HTMLElement>("[data-rad]").forEach((rad) => {
    const over = rad.querySelector<HTMLElement>(".over")!;
    let x0 = 0, y0 = 0, dx = 0, lage: "nej" | "kanske" | "drar" = "nej", id = -1;

    rad.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      x0 = e.clientX; y0 = e.clientY; dx = 0; lage = "kanske"; id = e.pointerId;
    });
    rad.addEventListener("pointermove", (e) => {
      if (e.pointerId !== id || lage === "nej") return;
      const ddx = e.clientX - x0, ddy = e.clientY - y0;
      if (lage === "kanske") {
        if (Math.abs(ddy) > 8 && Math.abs(ddy) > Math.abs(ddx)) { lage = "nej"; return; }
        if (ddx < -8 && Math.abs(ddx) > Math.abs(ddy)) {
          lage = "drar";
          rad.classList.add("drar");
          rad.setPointerCapture(e.pointerId);
        } else return;
      }
      dx = Math.min(0, ddx);
      over.style.transform = `translateX(${dx}px)`;
    });
    const slut = (e: PointerEvent) => {
      if (e.pointerId !== id) return;
      const drog = lage === "drar";
      lage = "nej";
      rad.classList.remove("drar");
      if (!drog) return;
      if (-dx > rad.offsetWidth * GRANS) void dolj(rad);
      else over.style.transform = "";
    };
    rad.addEventListener("pointerup", slut);
    rad.addEventListener("pointercancel", slut);
    // Ett svep ska inte också öppna titeln.
    over.addEventListener("click", (e) => {
      if (dx < -8) { e.preventDefault(); dx = 0; }
    });
  });

  // VoiceOver: den dolda knappen i varje rad.
  lista.addEventListener("click", (e) => {
    const k = (e.target as Element).closest<HTMLElement>("[data-dolj]");
    const rad = k?.closest<HTMLElement>("[data-rad]");
    if (rad) void dolj(rad);
  });
}

// ── Start ────────────────────────────────────────────────────────────────────

document.addEventListener("astro:page-load", () => {
  const nyss = document.querySelector<HTMLElement>("[data-nyss]");
  if (nyss && !nyss.dataset.init) {
    nyss.dataset.init = "1";
    initNyssSett(nyss);
  }
  const lista = document.querySelector<HTMLElement>("[data-fortsatt]");
  if (lista && !lista.dataset.init) {
    lista.dataset.init = "1";
    initSvep(lista);
  }
});
