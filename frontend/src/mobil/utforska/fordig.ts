// Scrob Mobil – högen i För dig (ForDig.astro). Ingången blir högen på samma plats.
// Svep (eller knapparna): vänster = Inte intresserad, uppåt = Begär, höger = Att se.
// Ångra tar tillbaka det senaste, även en begäran. Trailern laddas dold när kortet legat
// still en stund och tonar fram tidigast VISA_MS efter det, utan ljud. Trailerknappen
// startar den direkt med ljud. Bara en trailer spelar åt gången (se mobil:fordig i utvalda.ts).
import { angraBegaran, begarFranHog } from "../begaran";
import { visaToast } from "../toast";

type Handling = "vanster" | "upp" | "hoger";

const VANTA_MS = 300;
const VISA_MS = 2500;
const GE_UPP_MS = 9000;
const GRANS_X = 90;
const GRANS_Y = 80;
const rorelseAv = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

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
  const kvar: HTMLElement[] = [...ytan.querySelectorAll<HTMLElement>("[data-kort]")];
  const logg: { el: HTMLElement; handling: Handling }[] = [];
  let upptagen = false;
  let oppen = false;
  let synlig = true;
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
    kvarText.textContent = n ? `${n} av ${Math.max(totalt, n)} kvar · ny hög på måndag` : "Ny hög på måndag";
    const antal = (h: Handling) => logg.filter((l) => l.handling === h).length;
    klarText.textContent = logg.length
      ? `${antal("hoger")} i Att se, ${antal("upp")} begärda och ${antal("vanster")} bortvalda. Ny hög på måndag.`
      : "Ny hög på måndag.";
    angraKnapp.disabled = !logg.length || upptagen;
    valKnappar.forEach((b) => (b.disabled = !n || upptagen));
    const rubrik = ingang!.querySelector<HTMLElement>("[data-ingang-rubrik]");
    if (rubrik) rubrik.textContent = n === 0 ? "Klart för veckan" : n === 1 ? "1 nytt förslag" : `${n} nya förslag`;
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
  let timer = 0;
  let geUpp = 0;
  let visas = 0;
  let stannade = 0;

  function stoppaTrailer(): void {
    clearTimeout(timer);
    clearTimeout(geUpp);
    clearTimeout(visas);
    for (const el of ytan.querySelectorAll<HTMLElement>("[data-kort]")) {
      el.classList.remove("spelar");
      const ruta = el.querySelector<HTMLElement>("[data-ruta]");
      const iframe = ruta?.firstElementChild;
      if (iframe) setTimeout(() => iframe.remove(), 500);
      const ljud = el.querySelector<HTMLButtonElement>("[data-ljud]");
      if (ljud) satt_ljud(ljud, false);
    }
  }

  function satt_ljud(ljud: HTMLButtonElement, pa: boolean): void {
    ljud.setAttribute("aria-pressed", String(pa));
    ljud.setAttribute("aria-label", pa ? "Stäng av ljudet" : "Slå på ljudet");
  }

  function startaTrailer(el: HTMLElement, medLjud: boolean): void {
    const nyckel = el.dataset.trailer;
    const ruta = el.querySelector<HTMLElement>("[data-ruta]");
    if (!nyckel || !ruta || !oppen) return;
    if (!medLjud && (rorelseAv() || !synlig || document.hidden)) return;
    document.dispatchEvent(new CustomEvent("mobil:trailer", { detail: { kalla: "fordig" } }));
    const q = new URLSearchParams({
      autoplay: "1", mute: medLjud ? "0" : "1", controls: "0", playsinline: "1",
      rel: "0", iv_load_policy: "3", disablekb: "1", fs: "0", modestbranding: "1",
      enablejsapi: "1", origin: location.origin, start: "4",
    });
    const iframe = document.createElement("iframe");
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(nyckel)}?${q}`;
    iframe.allow = "autoplay; encrypted-media; picture-in-picture";
    iframe.title = "Trailer";
    iframe.tabIndex = -1;
    iframe.addEventListener("load", () => {
      iframe.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*");
    });
    delete el.dataset.startad;
    ruta.replaceChildren(iframe);
    satt_ljud(el.querySelector<HTMLButtonElement>("[data-ljud]")!, medLjud);
    if (medLjud) {
      stannade = performance.now() - VISA_MS; // visas så fort den spelar
      el.classList.add("spelar");
    }
    clearTimeout(geUpp);
    geUpp = window.setTimeout(() => {
      if (!el.dataset.startad) stoppaTrailer();
    }, GE_UPP_MS);
  }

  function planera(): void {
    stoppaTrailer();
    stannade = performance.now();
    const el = kvar[0];
    if (el && oppen) timer = window.setTimeout(() => startaTrailer(el, false), VANTA_MS);
  }

  window.addEventListener("message", (e) => {
    if (!/^https:\/\/www\.youtube(-nocookie)?\.com$/.test(e.origin) || typeof e.data !== "string") return;
    let d: { event?: string; info?: { playerState?: number } };
    try { d = JSON.parse(e.data); } catch { return; }
    const el = kvar[0];
    const iframe = el?.querySelector("iframe");
    if (!iframe || e.source !== iframe.contentWindow) return;
    if (d.event !== "infoDelivery" || typeof d.info?.playerState !== "number") return;
    const lage = d.info.playerState;
    if (lage === 0) {
      stoppaTrailer();
      return;
    }
    if (lage !== 1 || el.dataset.startad) return;
    el.dataset.startad = "1";
    clearTimeout(geUpp);
    visas = window.setTimeout(() => {
      if (iframe.isConnected && kvar[0] === el) el.classList.add("spelar");
    }, Math.max(0, stannade + VISA_MS - performance.now()));
  }, { signal });

  // ── Handlingarna ───────────────────────────────────────────────────────────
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
      planera();
    }
  }

  async function angra(): Promise<void> {
    const sista = logg[logg.length - 1];
    if (!sista || upptagen) return;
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
      planera();
    }
  }

  // ── Svepet ─────────────────────────────────────────────────────────────────
  let start: { x: number; y: number; id: number } | null = null;
  let flyttat = false;
  let dx = 0;
  let dy = 0;

  ytan.addEventListener("pointerdown", (e) => {
    const el = kvar[0];
    if (!el || upptagen || !el.contains(e.target as Node) || (e.target as Element).closest("button")) return;
    start = { x: e.clientX, y: e.clientY, id: e.pointerId };
    flyttat = false;
    dx = dy = 0;
    el.setPointerCapture(e.pointerId);
  }, { signal });
  ytan.addEventListener("pointermove", (e) => {
    const el = kvar[0];
    if (!start || !el || e.pointerId !== start.id) return;
    dx = e.clientX - start.x;
    dy = Math.min(20, e.clientY - start.y);
    if (!flyttat && Math.hypot(dx, dy) > 6) {
      flyttat = true;
      el.classList.add("drar");
      if (el.classList.contains("spelar")) el.classList.remove("spelar");
      clearTimeout(timer);
      clearTimeout(visas);
    }
    if (flyttat) satt(el, dx, dy);
  }, { signal });
  const slapp = (e: PointerEvent) => {
    const el = kvar[0];
    if (!start || !el || e.pointerId !== start.id) return;
    start = null;
    if (!flyttat) return;
    if (dx > GRANS_X) void utfor("hoger");
    else if (dx < -GRANS_X) void utfor("vanster");
    else if (dy < -GRANS_Y) void utfor("upp");
    else {
      tillbaka(el);
      planera();
    }
  };
  ytan.addEventListener("pointerup", slapp, { signal });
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
    oppen = true;
    ingang.hidden = true;
    hog.hidden = false;
    document.dispatchEvent(new CustomEvent("mobil:fordig", { detail: { aktiv: true } }));
    rita();
    planera();
  }, { signal });
  hog.querySelector("[data-stang]")!.addEventListener("click", () => {
    oppen = false;
    stoppaTrailer();
    hog.hidden = true;
    ingang.hidden = false;
    document.dispatchEvent(new CustomEvent("mobil:fordig", { detail: { aktiv: false } }));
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
      stoppaTrailer();
      startaTrailer(el, true);
      return;
    }
    const ljud = t.closest<HTMLButtonElement>("[data-ljud]");
    if (ljud) {
      e.preventDefault();
      const pa = ljud.getAttribute("aria-pressed") !== "true";
      el.querySelector("iframe")?.contentWindow?.postMessage(JSON.stringify({ event: "command", func: pa ? "unMute" : "mute", args: [] }), "*");
      satt_ljud(ljud, pa);
    }
  }, { signal });

  // Bara en trailer åt gången, och ingen när högen är utanför skärmen eller appen i bakgrunden.
  document.addEventListener("mobil:trailer", (e) => {
    if ((e as CustomEvent).detail?.kalla !== "fordig") stoppaTrailer();
  }, { signal });
  const iakttagare = new IntersectionObserver(([post]) => {
    synlig = post.isIntersecting;
    if (synlig) planera(); else stoppaTrailer();
  }, { threshold: 0.6 });
  iakttagare.observe(ytan);
  document.addEventListener("visibilitychange", () => (document.hidden ? stoppaTrailer() : planera()), { signal });
  document.addEventListener("astro:before-swap", () => {
    stoppaTrailer();
    iakttagare.disconnect();
    slut.abort();
  }, { once: true, signal });

  rita();
}

document.addEventListener("astro:page-load", () => {
  const sektion = document.querySelector<HTMLElement>("[data-fordig]");
  if (sektion && !sektion.dataset.init) {
    sektion.dataset.init = "1";
    init(sektion);
  }
});
