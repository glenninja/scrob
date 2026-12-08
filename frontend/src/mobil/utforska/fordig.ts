// Scrob Mobil – högen i För dig (ForDig.astro). Ingången blir högen på samma plats.
// Svep (eller knapparna): vänster = Inte intresserad, uppåt = Begär, höger = Att se.
// Ångra tar tillbaka det senaste, även en begäran. Trailern startar bara med Trailerknappen.
// Spelaren för översta kortet spelar dold och tyst i bakgrunden, så att ett tryck visar den direkt
// (iOS spelar bara upp med ljud efter ett tryck, och ett YouTube-fönster tar flera sekunder att ladda).
// Bara en trailer spelar åt gången: medan den spelar står Utvalt still (mobil:fordig).
// Finns trailern som fil på servern (data-fil) spelas den i den gemensamma spelaren (trailer.ts)
// utan YouTubes knappar och titel. Den laddas i förväg för översta kortet och startar vid trycket,
// eller av sig själv efter AUTO_MS om det är valt i inställningarna (data-autostart). Ljudet följer
// valet (trailer.ts). Tryck på trailern visar kortet igen; långtryck på kortet visar den i helskärm.
// Medan högen är öppen står Utvalt still (mobil:fordig), så att spelaren bara behövs här.
// Går filen inte att spela tas YouTube-spelaren i stället.
import { navigate } from "astro:transitions/client";
import { angraBegaran, begarFranHog } from "../begaran";
import { visaToast } from "../toast";
import { ager, inbyggdHelskarm, helskarm, laddaIn, lasKort, sattLjud, spela, spelare, stoppa as stoppaFil } from "./trailer";

type Handling = "vanster" | "upp" | "hoger";

const GE_UPP_MS = 9000;
const NY_HOG_MS = 1500; // paus efter sista kortet innan nya förslag hämtas (hinner ångra)
const OPPNA = "mobil_oppna_hog";
// YouTube visar titel och logga de första sekunderna av uppspelningen.
const VARM_MS = 3000; // så länge YouTubes titel och logga syns efter start eller spolning
const VISA_KORT_MS = 300; // från tryck till bild när spelaren redan rullar
const VARV_MS = 15000; // den dolda spelaren spolar tillbaka hit, så att man missar högst så mycket
const VISA_MS = 2500; // från start till bild när den inte hann förvärmas
const START_S = 2; // trailern börjar här (hoppar över bolagsloggor)
const AUTO_MS = 1500; // autostart: så länge visas kortet innan trailern börjar
const LANG_MS = 500; // långtryck
// Ett snabbt svep räknas även om det är kort.
const SNABB_PX = 40;
const SNABB_FART = 0.5; // px per ms
const rorelseAv = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const GRANS_X = 90;
const GRANS_Y = 80;

async function anrop(url: string, init: RequestInit = {}): Promise<void> {
  const res = await fetch(url, { credentials: "same-origin", ...init });
  if (!res.ok) {
    let text = "";
    try { text = (await res.json()).detail ?? ""; } catch { /* inget */ }
    throw new Error(typeof text === "string" && text ? text : String(res.status));
  }
}

function init(sektion: HTMLElement): void {
  const ingang = sektion.querySelector<HTMLButtonElement>("[data-ingang]");
  const hog = sektion.querySelector<HTMLElement>("[data-hog]");
  if (!ingang || !hog) return;
  const ytan = hog.querySelector<HTMLElement>("[data-ytan]")!;
  const kvarText = hog.querySelector<HTMLElement>("[data-kvar]")!;
  const klar = hog.querySelector<HTMLElement>("[data-klar]")!;
  const klarText = hog.querySelector<HTMLElement>("[data-klar-text]")!;
  const angraKnapp = hog.querySelector<HTMLButtonElement>("[data-angra]")!;
  const valKnappar = [...hog.querySelectorAll<HTMLButtonElement>("[data-handling]")];
  const totalt = Number(sektion.dataset.totalt) || 0;
  const svep = sektion.dataset.styrning !== "knappar";
  const test = Boolean(sektion.dataset.test); // testläget lär inte högen något
  const autostart = Boolean(sektion.dataset.autostart);
  const kvar: HTMLElement[] = [...ytan.querySelectorAll<HTMLElement>("[data-kort]")];
  const logg: { el: HTMLElement; handling: Handling }[] = [];
  let upptagen = false;
  let oppen = false;
  const slut = new AbortController();
  const signal = slut.signal;

  // ── Hur högen ser ut ───────────────────────────────────────────────────────
  function rita(): void {
    kvar.forEach((el, i) => {
      el.hidden = i > 2;
      el.classList.toggle("bakom1", i === 1);
      el.classList.toggle("bakom2", i === 2);
      el.setAttribute("aria-hidden", String(i !== 0));
    });
    klar.hidden = kvar.length > 0;
    const n = kvar.length;
    kvarText.textContent = n ? `${n} av ${Math.max(totalt, n)} kvar` : "";
    const antal = (h: Handling) => logg.filter((l) => l.handling === h).length;
    klarText.textContent = logg.length
      ? `${antal("hoger")} i Att se, ${antal("upp")} begärda och ${antal("vanster")} bortvalda. Hämtar nya förslag …`
      : "Hämtar nya förslag …";
    angraKnapp.disabled = !logg.length || upptagen;
    valKnappar.forEach((b) => (b.disabled = !n || upptagen));
    const rubrik = ingang!.querySelector<HTMLElement>("[data-ingang-rubrik]");
    if (rubrik) rubrik.textContent = n === 1 ? "1 nytt förslag" : `${n} nya förslag`;
  }

  function satt(el: HTMLElement, dx: number, dy: number): void {
    el.style.setProperty("--dx", String(dx));
    el.style.setProperty("--dy", String(dy));
    el.style.setProperty("--hoger", String(Math.max(0, Math.min(1, dx / 80))));
    el.style.setProperty("--vanster", String(Math.max(0, Math.min(1, -dx / 80))));
    el.style.setProperty("--upp", String(Math.max(0, Math.min(1, -dy / 90 - Math.abs(dx) / 160))));
  }

  function ut(el: HTMLElement, h: Handling): Promise<void> {
    el.classList.remove("drar");
    satt(el, h === "hoger" ? 520 : h === "vanster" ? -520 : 0, h === "upp" ? -420 : 0);
    el.style.opacity = "0";
    return new Promise((klart) => setTimeout(klart, rorelseAv() ? 0 : 280));
  }

  function tillbaka(el: HTMLElement): void {
    el.classList.remove("drar");
    el.style.opacity = "";
    satt(el, 0, 0);
  }

  // ── Trailern ───────────────────────────────────────────────────────────────
  // Förvärmning: spelaren för översta kortet rullar dold och tyst och spolar tillbaka till början
  // var VARV_MS. YouTube visar titel, logga och knappar efter start, spolning och paus, så ett tryck
  // på Trailer spolar inte: det slår bara på ljudet, och bilden visas när YouTubes knappar försvunnit.
  // Gick förvärmningen inte (iOS kan vägra dold uppspelning) startar trycket spelaren och bilden
  // visas VISA_MS efter att den börjat spela.
  let geUpp = 0;
  let spelar = false;
  let varv = 0;
  const senaste = new WeakMap<HTMLElement, number>();
  const varmStart = new WeakMap<HTMLElement, number>();
  const skicka = (iframe: HTMLIFrameElement | null | undefined, func: string, args: unknown[] = []) =>
    iframe?.contentWindow?.postMessage(JSON.stringify({ event: "command", func, args }), "*");

  const filSpelar = (el: HTMLElement | undefined) => Boolean(el && ager(el));
  let auto = 0;

  function laddar(el: HTMLElement, pa: boolean): void {
    el.querySelector<HTMLButtonElement>("[data-spela]")?.toggleAttribute("data-laddar", pa);
  }

  /** Tar bort alla spelare och visar korten igen. */
  function stoppaTrailer(): void {
    clearTimeout(geUpp);
    clearTimeout(varv);
    clearTimeout(auto);
    spelar = false;
    stoppaFil(ytan);
    for (const el of ytan.querySelectorAll<HTMLElement>("[data-kort]")) {
      el.classList.remove("spelar");
      el.querySelector("[data-ruta] iframe")?.remove();
      delete el.dataset.redo;
      delete el.dataset.startad;
      delete el.dataset.villSpela;
      varmStart.delete(el);
      senaste.delete(el);
      laddar(el, false);
      const ljud = el.querySelector<HTMLButtonElement>("[data-ljud]");
      if (ljud) satt_ljud(ljud, false);
    }
  }

  function satt_ljud(ljud: HTMLButtonElement, pa: boolean): void {
    ljud.setAttribute("aria-pressed", String(pa));
    ljud.setAttribute("aria-label", pa ? "Stäng av ljudet" : "Slå på ljudet");
  }

  /** Filen i den gemensamma spelaren: laddas och står still tills den startas. */
  function laddaFil(el: HTMLElement, ruta: HTMLElement, fortsatt = false): void {
    const info = lasKort(el)!;
    laddaIn(ruta, { ...info, start: el.dataset.filStart ? info.start : START_S }, {
      playing: () => {
        if (kvar[0] !== el || !el.dataset.villSpela || el.dataset.startad) return;
        // Bilden visas när den faktiskt rullar; ingen YouTube-text att vänta ut.
        visa(el, 120);
        satt_ljud(el.querySelector<HTMLButtonElement>("[data-ljud]")!, !spelare().muted);
      },
      ended: () => {
        if (kvar[0] !== el) return;
        el.dataset.avbruten = "1"; // ingen ny autostart på samma kort
        stoppaTrailer();
        forladda();
      },
      error: () => {
        // Filen gick inte (borttagen eller trasig): YouTube i stället.
        const ville = Boolean(el.dataset.villSpela);
        delete el.dataset.fil;
        delete el.dataset.redo;
        stoppaFil(el);
        skapaSpelare(el);
        if (ville) startaTrailer(el);
      },
    }, fortsatt);
    el.dataset.redo = "1";
  }

  function skapaSpelare(el: HTMLElement): void {
    const nyckel = el.dataset.trailer;
    const ruta = el.querySelector<HTMLElement>("[data-ruta]");
    if (!nyckel || !ruta) return;
    if (el.dataset.fil) {
      laddaFil(el, ruta);
      return;
    }
    const q = new URLSearchParams({
      autoplay: "1", mute: "1", controls: "0", playsinline: "1",
      rel: "0", iv_load_policy: "3", disablekb: "1", fs: "0", modestbranding: "1",
      enablejsapi: "1", origin: location.origin, start: String(START_S),
    });
    const iframe = document.createElement("iframe");
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(nyckel)}?${q}`;
    iframe.allow = "autoplay; encrypted-media; picture-in-picture";
    iframe.title = "Trailer";
    iframe.tabIndex = -1;
    iframe.addEventListener("load", () => {
      iframe.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*");
    });
    ruta.replaceChildren(iframe);
  }

  /** Startar spelaren för översta kortet, dold och utan ljud. */
  function forladda(): void {
    const el = kvar[0];
    if (!el || !oppen || spelar || document.hidden || el.querySelector("[data-ruta] iframe") || filSpelar(el)) return;
    skapaSpelare(el);
    // Autostart (inställning): kortet visas en stund först, och ett kort jag stoppat startar inte igen.
    clearTimeout(auto);
    if (autostart && !el.dataset.avbruten && el.dataset.trailer) {
      auto = window.setTimeout(() => {
        if (kvar[0] === el && oppen && !spelar && !upptagen && !document.hidden) startaTrailer(el, true);
      }, AUTO_MS);
    }
  }

  function visa(el: HTMLElement, efter: number): void {
    clearTimeout(geUpp);
    el.dataset.startad = "1";
    geUpp = window.setTimeout(() => {
      if (kvar[0] !== el || !(el.querySelector("[data-ruta] iframe") || filSpelar(el))) return;
      laddar(el, false);
      el.classList.add("spelar");
    }, efter);
  }

  function startaTrailer(el: HTMLElement, franAuto = false): void {
    if (!el.dataset.trailer || !oppen) return;
    document.dispatchEvent(new CustomEvent("mobil:trailer", { detail: { kalla: "fordig" } }));
    spelar = true;
    clearTimeout(auto);
    clearTimeout(varv);
    el.dataset.villSpela = "1";
    laddar(el, true);
    satt_ljud(el.querySelector<HTMLButtonElement>("[data-ljud]")!, true);
    if (el.dataset.fil) {
      // Gemensam spelare: ljud enligt valet (trailer.ts); vägrar Safari spelar den utan ljud.
      if (!filSpelar(el)) skapaSpelare(el);
      void spela();
    }
    const iframe = el.querySelector<HTMLIFrameElement>("[data-ruta] iframe");
    const borjade = varmStart.get(el);
    if (iframe && el.dataset.redo && borjade !== undefined && senaste.get(el) === 1) {
      // Rullar redan: bara ljud på (inom trycket), ingen spolning som tar fram YouTubes knappar.
      skicka(iframe, "unMute");
      visa(el, Math.max(VISA_KORT_MS, VARM_MS - (performance.now() - borjade)));
    } else if (iframe && el.dataset.redo) {
      skicka(iframe, "playVideo");
      skicka(iframe, "unMute");
    } else if (!iframe && !el.dataset.fil) {
      skapaSpelare(el);
    }
    if (!el.dataset.startad) {
      clearTimeout(geUpp);
      geUpp = window.setTimeout(() => {
        if (el.dataset.startad) return;
        if (franAuto) el.dataset.avbruten = "1"; // tyst: Safari vägrade (strömsparläge)
        stoppaTrailer();
        forladda();
        if (!franAuto) visaToast("Trailern gick inte att starta.");
      }, GE_UPP_MS);
    }
  }

  window.addEventListener("message", (e) => {
    if (!/^https:\/\/www\.youtube(-nocookie)?\.com$/.test(e.origin) || typeof e.data !== "string") return;
    let d: { event?: string; info?: { playerState?: number } };
    try { d = JSON.parse(e.data); } catch { return; }
    const el = kvar[0];
    const iframe = el?.querySelector<HTMLIFrameElement>("[data-ruta] iframe");
    if (!iframe || e.source !== iframe.contentWindow) return;
    if (!el.dataset.redo) {
      el.dataset.redo = "1";
      // Trycket kom innan spelaren var klar: starta nu.
      if (el.dataset.villSpela && !el.dataset.startad) {
        skicka(iframe, "playVideo");
        skicka(iframe, "unMute");
      }
    }
    if (d.event !== "infoDelivery" || typeof d.info?.playerState !== "number") return;
    const lage = d.info.playerState;
    senaste.set(el, lage);
    // Slut, eller pausad under uppspelning (då visar YouTube sina knappar och förslag): tillbaka till kortet.
    if (lage === 0 || (lage === 2 && el.dataset.startad)) {
      stoppaTrailer();
      forladda();
      return;
    }
    if (lage !== 1) return;
    if (!el.dataset.villSpela) {
      if (!varmStart.has(el)) {
        varmStart.set(el, performance.now());
        // Tillbaka till början med jämna mellanrum medan den rullar dold.
        const runda = () => {
          varv = window.setTimeout(() => {
            if (el.dataset.villSpela || kvar[0] !== el || !iframe.isConnected) return;
            skicka(iframe, "seekTo", [START_S, true]);
            varmStart.set(el, performance.now());
            runda();
          }, VARV_MS);
        };
        clearTimeout(varv);
        runda();
      }
      return;
    }
    if (el.dataset.startad) return;
    skicka(iframe, "unMute");
    visa(el, VISA_MS);
  }, { signal });

  // ── Handlingarna ───────────────────────────────────────────────────────────
  // Fas 3: varje svep sparas som en signal som formar nästa hög. Misslyckas det märks inget.
  const SIGNAL: Record<Handling, string> = { hoger: "att_se", upp: "begar", vanster: "nej" };
  function skickaSignal(el: HTMLElement, h: Handling): void {
    if (test) return;
    const genrer = (el.dataset.genrer ?? "").split(",").filter(Boolean).map(Number);
    void anrop("/api/proxy/mobil/fordig/signal", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ typ: el.dataset.typ, tmdb_id: Number(el.dataset.tmdb), handling: SIGNAL[h], titel: el.dataset.namn ?? "", genrer }),
    }).catch(() => { /* inget */ });
  }
  function glomSignal(el: HTMLElement): void {
    if (test) return;
    void anrop(`/api/proxy/mobil/fordig/signal?typ=${el.dataset.typ}&tmdb_id=${el.dataset.tmdb}`, { method: "DELETE" }).catch(() => { /* inget */ });
  }

  async function utfor(h: Handling): Promise<void> {
    const el = kvar[0];
    if (!el || upptagen) return;
    upptagen = true;
    stoppaTrailer();
    const typ = el.dataset.typ!;
    const tmdb = el.dataset.tmdb!;
    const namn = el.dataset.namn ?? "";
    rita();
    try {
      if (h === "upp") {
        // Kortet lyfts medan begäran pågår (panelen öppnas för serier) och åker iväg när den gått.
        satt(el, 0, -24);
        if (!(await begarFranHog(typ, tmdb, namn))) {
          tillbaka(el);
          return;
        }
        await ut(el, h);
      } else {
        const fard = ut(el, h);
        if (h === "hoger") {
          await anrop("/api/proxy/mobil/att-se", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ typ, tmdb_id: Number(tmdb) }),
          });
        } else {
          const genrer = (el.dataset.genrer ?? "").split(",").filter(Boolean).map(Number);
          await anrop("/api/proxy/mobil/ej-intresserad", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ typ, tmdb_id: Number(tmdb), genrer }),
          });
        }
        await fard;
      }
      skickaSignal(el, h);
      kvar.shift();
      el.hidden = true;
      el.classList.remove("spelar");
      logg.push({ el, handling: h });
    } catch (e) {
      tillbaka(el);
      visaToast(`Det gick inte: ${(e as Error).message}`);
    } finally {
      upptagen = false;
      rita();
      stoppaTrailer();
      forladda();
      if (!kvar.length) planeraNyHog();
    }
  }

  // Genomsvept: sidan laddas om med en ny hög (backend bygger den) som öppnas direkt.
  let nyHog = 0;
  function planeraNyHog(): void {
    clearTimeout(nyHog);
    nyHog = window.setTimeout(() => {
      sessionStorage.setItem(OPPNA, "1");
      void navigate(location.pathname + location.search, { history: "replace" });
    }, NY_HOG_MS);
  }

  async function angra(): Promise<void> {
    const sista = logg[logg.length - 1];
    if (!sista || upptagen) return;
    clearTimeout(nyHog);
    upptagen = true;
    rita();
    const { el, handling } = sista;
    const typ = el.dataset.typ!;
    const tmdb = el.dataset.tmdb!;
    try {
      if (handling === "hoger") {
        await anrop(`/api/proxy/mobil/att-se?typ=${typ}&tmdb_id=${tmdb}`, { method: "DELETE" });
      } else if (handling === "vanster") {
        await anrop(`/api/proxy/mobil/ej-intresserad?typ=${typ}&tmdb_id=${tmdb}`, { method: "DELETE" });
      } else if (!(await angraBegaran(typ, tmdb, el.dataset.namn ?? ""))) {
        return;
      }
      logg.pop();
      glomSignal(el);
      stoppaTrailer();
      kvar.unshift(el);
      // Kortet kommer tillbaka från det håll det försvann åt.
      el.classList.add("drar");
      el.hidden = false;
      el.style.opacity = "0";
      satt(el, handling === "hoger" ? 520 : handling === "vanster" ? -520 : 0, handling === "upp" ? -420 : 0);
      void el.offsetWidth;
      tillbaka(el);
    } catch (e) {
      visaToast(`Det gick inte att ångra: ${(e as Error).message}`);
    } finally {
      upptagen = false;
      rita();
      stoppaTrailer();
      forladda();
    }
  }

  // ── Svepet ─────────────────────────────────────────────────────────────────
  let start: { x: number; y: number; id: number } | null = null;
  let flyttat = false;
  let dx = 0;
  let dy = 0;

  let startTid = 0;
  ytan.addEventListener("pointerdown", (e) => {
    // Ett avslutat svep ger oftast inget klick på pekskärm; nollställ så att nästa tryck går fram.
    flyttat = false;
    const el = kvar[0];
    if (!svep || !el || upptagen || !el.contains(e.target as Node) || (e.target as Element).closest("button")) return;
    start = { x: e.clientX, y: e.clientY, id: e.pointerId };
    startTid = performance.now();
    flyttat = false;
    dx = dy = 0;
    try { el.setPointerCapture(e.pointerId); } catch { /* pekaren redan släppt */ }
  }, { signal });
  ytan.addEventListener("pointermove", (e) => {
    const el = kvar[0];
    if (!start || !el || e.pointerId !== start.id) return;
    dx = e.clientX - start.x;
    dy = Math.min(20, e.clientY - start.y);
    if (!flyttat && Math.hypot(dx, dy) > 6) {
      flyttat = true;
      el.classList.add("drar");
      if (spelar) stoppaTrailer();
    }
    if (flyttat) satt(el, dx, dy);
  }, { signal });
  const slapp = (e: PointerEvent) => {
    const el = kvar[0];
    if (!start || !el || e.pointerId !== start.id) return;
    start = null;
    if (!flyttat) return;
    // Långt nog, eller kort men snabbt, i den riktning som dominerar.
    const fart = Math.hypot(dx, dy) / Math.max(1, performance.now() - startTid);
    const snabb = fart > SNABB_FART && Math.hypot(dx, dy) > SNABB_PX;
    const sidled = Math.abs(dx) >= Math.abs(dy);
    if (sidled && (dx > GRANS_X || (snabb && dx > 0))) void utfor("hoger");
    else if (sidled && (dx < -GRANS_X || (snabb && dx < 0))) void utfor("vanster");
    else if (!sidled && (dy < -GRANS_Y || (snabb && dy < 0))) void utfor("upp");
    else {
      tillbaka(el);
      forladda();
    }
  };
  ytan.addEventListener("pointerup", slapp, { signal });
  // Safari tar annars över ett svep uppåt som en rullning av sidan (och avbryter svepet).
  ytan.addEventListener("touchmove", (e) => {
    if (start) e.preventDefault();
  }, { passive: false, signal });
  ytan.addEventListener("pointercancel", slapp, { signal });
  // Ett svep ska inte räknas som ett tryck på länken till titelsidan.
  ytan.addEventListener("click", (e) => {
    if (flyttat) {
      e.preventDefault();
      e.stopPropagation();
      flyttat = false;
    }
  }, { capture: true, signal });

  // ── Knappar ────────────────────────────────────────────────────────────────
  ingang.addEventListener("click", () => {
    // Högen tar över trailern: Utvalt står still medan den är öppen.
    document.dispatchEvent(new CustomEvent("mobil:fordig", { detail: { aktiv: true } }));
    oppen = true;
    ingang.hidden = true;
    hog.hidden = false;
    rita();
    forladda();
  }, { signal });
  hog.querySelector("[data-stang]")!.addEventListener("click", () => {
    oppen = false;
    stoppaTrailer();
    document.dispatchEvent(new CustomEvent("mobil:fordig", { detail: { aktiv: false } }));
    hog.hidden = true;
    ingang.hidden = false;
    ingang.focus();
  }, { signal });
  angraKnapp.addEventListener("click", () => void angra(), { signal });
  for (const b of valKnappar) b.addEventListener("click", () => void utfor(b.dataset.handling as Handling), { signal });
  ytan.addEventListener("click", (e) => {
    const t = e.target as Element;
    const el = kvar[0];
    if (!el) return;
    if (t.closest("[data-spela]")) {
      e.preventDefault();
      if (!el.dataset.villSpela) startaTrailer(el);
      spelare().muted = false; // helskärm med ljud (startaTrailer följer annars valet)
      return;
    }
    const ljud = t.closest<HTMLButtonElement>("[data-ljud]");
    if (ljud) {
      e.preventDefault();
      const pa = ljud.getAttribute("aria-pressed") !== "true";
      if (filSpelar(el)) sattLjud(pa); // gäller alla trailers under besöket
      else el.querySelector("iframe")?.contentWindow?.postMessage(JSON.stringify({ event: "command", func: pa ? "unMute" : "mute", args: [] }), "*");
      satt_ljud(ljud, pa);
      return;
    }
    // Tryck på trailern: tillbaka till kortet (och ingen ny autostart på det).
    // Kortet fångar pekaren (svepet), så klicket kan landa på kortet: titta på var trycket var.
    const r = el.querySelector("[data-video]")?.getBoundingClientRect();
    const iVideon = t.closest("[data-video]") || (r && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom);
    if (iVideon && el.classList.contains("spelar")) {
      e.preventDefault();
      el.dataset.avbruten = "1";
      stoppaTrailer();
      forladda();
    }
  }, { signal });

  // Ljudet ändrat någon annanstans (Utvalt, eller första trycket som låste upp ljudet).
  document.addEventListener("mobil:trailerljud", () => {
    const el = kvar[0];
    const knapp = el?.querySelector<HTMLButtonElement>("[data-ljud]");
    if (knapp && filSpelar(el)) satt_ljud(knapp, !spelare().muted);
  }, { signal });

  // ── Långtryck: trailern i helskärm ─────────────────────────────────────────
  let lang = 0;
  let langtryckt = false;
  ytan.addEventListener("pointerdown", (e) => {
    langtryckt = false;
    const el = kvar[0];
    clearTimeout(lang);
    if (!el?.dataset.fil || upptagen || !el.contains(e.target as Node) || (e.target as Element).closest("button")) return;
    const x = e.clientX;
    const y = e.clientY;
    const flytta = (m: PointerEvent) => { if (Math.hypot(m.clientX - x, m.clientY - y) > 8) clearTimeout(lang); };
    const slut = new AbortController();
    const lyss = { signal: AbortSignal.any([signal, slut.signal]) };
    const avbryt = () => { clearTimeout(lang); slut.abort(); };
    // Helskärmen måste öppnas i ett tryck: när fingret släpps efter långtrycket.
    const slapp = () => {
      avbryt();
      if (langtryckt && kvar[0] === el) oppnaHelskarm(el);
    };
    ytan.addEventListener("pointermove", flytta, lyss);
    ytan.addEventListener("touchend", slapp, lyss);
    ytan.addEventListener("pointerup", (u) => { if (u.pointerType !== "touch") slapp(); }, lyss);
    ytan.addEventListener("pointercancel", avbryt, lyss);
    ytan.addEventListener("touchcancel", avbryt, lyss);
    lang = window.setTimeout(() => {
      if (kvar[0] !== el || flyttat) return;
      langtryckt = true;
      start = null; // inget svep av samma tryck
      tillbaka(el);
    }, LANG_MS);
  }, { signal });
  ytan.addEventListener("click", (e) => {
    if (!langtryckt) return;
    langtryckt = false;
    e.preventDefault();
    e.stopPropagation();
  }, { capture: true, signal });

  function oppnaHelskarm(el: HTMLElement): void {
    const info = lasKort(el);
    if (!info) return;
    // Filen ligger redan i kortet: iPhones egen helskärm, och sedan fortsätter den på kortet.
    const ruta = el.querySelector<HTMLElement>("[data-ruta]");
    const borjan = el.dataset.filStart ? info.start : START_S;
    if (ruta && inbyggdHelskarm(ruta, borjan, () => {
      if (kvar[0] !== el || spelare().ended) {
        el.dataset.avbruten = "1";
        stoppaTrailer();
        forladda();
      }
    })) {
      if (!el.dataset.villSpela) startaTrailer(el);
      spelare().muted = false; // helskärm med ljud (startaTrailer följer annars valet)
      return;
    }
    const pagaende = el.classList.contains("spelar");
    if (!pagaende) stoppaTrailer();
    clearTimeout(auto);
    clearTimeout(geUpp);
    spelar = true;
    helskarm({ ...info, start: el.dataset.filStart ? info.start : START_S }, el.dataset.namn ?? "", () => {
      // Tillbaka på kortet: fortsätter där den var (om den inte tog slut).
      spelar = false;
      el.classList.remove("spelar");
      delete el.dataset.startad;
      if (kvar[0] !== el || !oppen || spelare().ended) {
        el.dataset.avbruten = "1";
        stoppaTrailer();
        forladda();
        return;
      }
      const ruta = el.querySelector<HTMLElement>("[data-ruta]")!;
      el.dataset.villSpela = "1";
      spelar = true;
      laddaFil(el, ruta, true);
      void spela();
    });
  }

  // Bara en trailer åt gången, och ingen när högen är utanför skärmen eller appen i bakgrunden.
  document.addEventListener("mobil:trailer", (e) => {
    if ((e as CustomEvent).detail?.kalla !== "fordig" && spelar) {
      stoppaTrailer();
      forladda();
    }
  }, { signal });
  const iakttagare = new IntersectionObserver(([post]) => {
    if (!post.isIntersecting && spelar) {
      stoppaTrailer();
      forladda();
    }
  }, { threshold: 0.6 });
  iakttagare.observe(ytan);
  document.addEventListener("visibilitychange", () => (document.hidden ? stoppaTrailer() : forladda()), { signal });
  document.addEventListener("astro:before-swap", () => {
    stoppaTrailer();
    iakttagare.disconnect();
    slut.abort();
  }, { once: true, signal });

  rita();
  if (sessionStorage.getItem(OPPNA)) {
    sessionStorage.removeItem(OPPNA);
    ingang.click();
    sektion.scrollIntoView({ block: "start" });
  }
}

document.addEventListener("astro:page-load", () => {
  const sektion = document.querySelector<HTMLElement>("[data-fordig]");
  if (sektion && !sektion.dataset.init) {
    sektion.dataset.init = "1";
    init(sektion);
  }
});
