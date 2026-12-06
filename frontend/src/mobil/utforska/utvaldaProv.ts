// Scrob Mobil – förhandsvisningen av Utvalt (UtvaldaProv.astro): vilket kort som visas, sidans
// färger och den ljudlösa trailern som tonar fram när man stannar på ett kort.
const VANTA_MS = 2500; // så länge man ska ha stannat på ett kort innan trailern startar
const GE_UPP_MS = 9000; // spelar den inte inom så här lång tid (till exempel strömsparläge) tas den bort
const rorelseAv = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
// Har man slagit på ljudet får nästa trailer också ljud (om Safari tillåter det).
const LJUD_NYCKEL = "mobil_trailer_ljud";
const villHaLjud = () => { try { return localStorage.getItem(LJUD_NYCKEL) === "1"; } catch { return false; } };
const sparaLjud = (pa: boolean) => { try { if (pa) localStorage.setItem(LJUD_NYCKEL, "1"); else localStorage.removeItem(LJUD_NYCKEL); } catch { /* privat läge */ } };

function initProv(sektion: HTMLElement): void {
  const spar = sektion.querySelector<HTMLElement>("[data-utvalda]")!;
  const kort = [...spar.querySelectorAll<HTMLElement>(".kort")];
  const staplar = [...sektion.querySelectorAll<HTMLElement>("[data-staplar] span")];
  const ambient = [...sektion.querySelectorAll<HTMLElement>("[data-ambient]")];
  let aktiv = 0;
  let timer = 0;
  let geUpp = 0;
  let synlig = true;
  let lage = -1; // YouTube-spelarens läge: 1 spelar, 2 pausad
  let ljudForsok = 0;
  const slut = new AbortController();
  const signal = slut.signal;

  function stoppaTrailer(): void {
    clearTimeout(timer);
    clearTimeout(geUpp);
    clearTimeout(ljudForsok);
    for (const k of kort) {
      const v = k.querySelector<HTMLElement>("[data-video]");
      if (v?.firstChild) {
        v.classList.remove("spelar");
        const iframe = v.firstElementChild;
        setTimeout(() => iframe?.remove(), 500);
      }
      const ljud = k.querySelector<HTMLButtonElement>("[data-ljud]");
      if (ljud) {
        ljud.hidden = true;
        ljud.setAttribute("aria-pressed", "false");
      }
    }
  }

  function startaTrailer(k: HTMLElement): void {
    const nyckel = k.dataset.trailer;
    const v = k.querySelector<HTMLElement>("[data-video]");
    if (!nyckel || !v || rorelseAv() || !synlig || document.hidden || bio.open) return;
    const q = new URLSearchParams({
      autoplay: "1", mute: "1", controls: "0", playsinline: "1", loop: "1", playlist: nyckel,
      rel: "0", iv_load_policy: "3", disablekb: "1", fs: "0", modestbranding: "1",
      enablejsapi: "1", origin: location.origin, start: "4",
    });
    const iframe = document.createElement("iframe");
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(nyckel)}?${q}`;
    iframe.allow = "autoplay; encrypted-media; picture-in-picture";
    iframe.title = "Trailer";
    iframe.tabIndex = -1;
    iframe.addEventListener("load", () => {
      // Be spelaren berätta när den spelar (YouTubes postMessage-protokoll).
      iframe.contentWindow?.postMessage(JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*");
    });
    // Trailern visas i en kvadrat (mindre beskuren än hela det stående kortet).
    const ruta = document.createElement("div");
    ruta.className = "trailer-ruta";
    ruta.append(iframe);
    lage = -1;
    v.replaceChildren(ruta);
    geUpp = window.setTimeout(() => {
      if (!v.classList.contains("spelar")) stoppaTrailer();
    }, GE_UPP_MS);
  }

  function valj(i: number): void {
    if (i === aktiv) return;
    aktiv = i;
    kort.forEach((k, j) => k.classList.toggle("aktiv", j === i));
    staplar.forEach((s, j) => s.classList.toggle("pa", j === i));
    ambient.forEach((a) => a.classList.toggle("pa", Number(a.dataset.ambient) === i));
  }

  function planera(): void {
    stoppaTrailer();
    timer = window.setTimeout(() => startaTrailer(kort[aktiv]), VANTA_MS);
  }

  // Svepet: under svepet görs så lite som möjligt (trailern tonas bara ut), och när det
  // stannat ser vi till att ett kort ligger mitt i. Safari stannade ibland mellan två kort.
  let ram = 0;
  let stilla = 0;
  let svep = false;
  let fingret = false;
  const steg = () => (kort.length > 1 ? kort[1].offsetLeft - kort[0].offsetLeft : spar.clientWidth);
  spar.addEventListener("touchstart", () => { fingret = true; }, { passive: true });
  spar.addEventListener("touchend", () => {
    fingret = false;
    clearTimeout(stilla);
    stilla = window.setTimeout(lagtill, 160);
  }, { passive: true });
  spar.addEventListener("touchcancel", () => { fingret = false; }, { passive: true });

  function lagtill(): void {
    // Ett tryck utan svep (till exempel på ljudknappen) ska inte starta om trailern.
    if (fingret || !svep) return;
    const i = Math.min(Math.max(Math.round(spar.scrollLeft / steg()), 0), kort.length - 1);
    const mal = i * steg();
    if (Math.abs(spar.scrollLeft - mal) > 2) {
      spar.scrollTo({ left: mal, behavior: rorelseAv() ? "auto" : "smooth" });
      return; // scroll-händelserna från scrollTo leder hit igen
    }
    svep = false;
    valj(i);
    planera();
  }

  spar.addEventListener("scroll", () => {
    if (!svep) {
      svep = true;
      clearTimeout(timer);
      clearTimeout(geUpp);
      for (const v of sektion.querySelectorAll<HTMLElement>("[data-video].spelar")) v.classList.remove("spelar");
    }
    cancelAnimationFrame(ram);
    ram = requestAnimationFrame(() => {
      const i = Math.round(spar.scrollLeft / steg());
      valj(Math.min(Math.max(i, 0), kort.length - 1));
    });
    clearTimeout(stilla);
    stilla = window.setTimeout(lagtill, 160);
  }, { passive: true });

  // Meddelanden från YouTube-spelaren: tona fram när den spelar, visa ljudknappen.
  window.addEventListener("message", (e) => {
    if (!/^https:\/\/www\.youtube(-nocookie)?\.com$/.test(e.origin) || typeof e.data !== "string") return;
    let d: { event?: string; info?: { playerState?: number } };
    try { d = JSON.parse(e.data); } catch { return; }
    const iframe = kort[aktiv]?.querySelector("iframe");
    if (!iframe || e.source !== iframe.contentWindow) return;
    if (d.event !== "infoDelivery" || typeof d.info?.playerState !== "number") return;
    lage = d.info.playerState;
    if (lage !== 1) return;
    const v = iframe.closest<HTMLElement>("[data-video]")!;
    if (v.classList.contains("spelar")) return;
    clearTimeout(geUpp);
    v.classList.add("spelar");
    const ljud = kort[aktiv].querySelector<HTMLButtonElement>("[data-ljud]")!;
    ljud.hidden = false;
    if (villHaLjud()) provaLjud(iframe, ljud);
  }, { signal });

  // Försök slå på ljudet utan tryck. Safari kan pausa videon då; spelar den inte en
  // stund senare går den tillbaka till ljudlöst (valet sparas, nästa trailer försöker igen).
  function kommando(iframe: HTMLIFrameElement, func: string): void {
    iframe.contentWindow?.postMessage(JSON.stringify({ event: "command", func, args: [] }), "*");
  }
  function provaLjud(iframe: HTMLIFrameElement, ljud: HTMLButtonElement): void {
    kommando(iframe, "unMute");
    satt(ljud, true);
    clearTimeout(ljudForsok);
    ljudForsok = window.setTimeout(() => {
      if (!iframe.isConnected || lage === 1) return;
      kommando(iframe, "mute");
      kommando(iframe, "playVideo");
      satt(ljud, false);
    }, 1200);
  }
  function satt(ljud: HTMLButtonElement, pa: boolean): void {
    ljud.setAttribute("aria-pressed", String(pa));
    ljud.setAttribute("aria-label", pa ? "Stäng av ljudet" : "Slå på ljudet");
  }

  // Trailern i helskärm: knappen bredvid högtalaren eller ett långtryck på kortet.
  const bio = sektion.querySelector<HTMLDialogElement>("[data-bio]")!;
  function oppnaBio(k: HTMLElement, medLjud: boolean): void {
    const nyckel = k.dataset.trailer;
    if (!nyckel) return;
    stoppaTrailer();
    clearTimeout(stilla);
    const q = new URLSearchParams({
      autoplay: "1", mute: medLjud ? "0" : "1", controls: "1", playsinline: "1", rel: "0",
      modestbranding: "1", iv_load_policy: "3", enablejsapi: "1", origin: location.origin,
    });
    const iframe = document.createElement("iframe");
    iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(nyckel)}?${q}`;
    iframe.title = "Trailer";
    iframe.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture";
    iframe.allowFullscreen = true;
    bio.querySelector("[data-bio-ruta]")!.replaceChildren(iframe);
    bio.querySelector("[data-bio-namn]")!.textContent = k.querySelector("h2")?.textContent?.trim() || k.querySelector<HTMLImageElement>(".logo")?.alt || "";
    bio.showModal();
  }
  bio.addEventListener("close", () => {
    bio.querySelector("[data-bio-ruta]")!.replaceChildren();
    planera();
  }, { signal });
  document.addEventListener("mobil:langtryck", (e) => {
    // Bara när trailern spelar; annars öppnar långtrycket snabbmenyn som vanligt.
    const k = ((e as CustomEvent).detail.el as HTMLElement).closest<HTMLElement>(".kort[data-trailer]");
    if (!k || !spar.contains(k) || !k.querySelector("[data-video].spelar")) return;
    e.preventDefault();
    oppnaBio(k, false);
  }, { signal });

  spar.addEventListener("click", (e) => {
    // Den gemensamma övergången till titelsidan sätts först när man trycker på kortet.
    // Med ett fast namn ritades bilden ovanpå allt i full storlek när man kom från en
    // annan flik (sidan har då inget motsvarande element), och det såg ut som ett flimmer.
    const lank = (e.target as Element).closest<HTMLAnchorElement>("a[href]");
    const vt = lank?.closest(".kort")?.querySelector<HTMLElement>("[data-vt]");
    if (vt) vt.style.setProperty("view-transition-name", vt.dataset.vt!);
    const helskarm = (e.target as Element).closest<HTMLElement>("[data-helskarm]");
    if (helskarm) {
      e.preventDefault();
      e.stopPropagation();
      oppnaBio(helskarm.closest<HTMLElement>(".kort")!, true);
      return;
    }
    const ljud = (e.target as Element).closest<HTMLButtonElement>("[data-ljud]");
    if (!ljud) return;
    e.preventDefault();
    e.stopPropagation();
    const iframe = ljud.closest(".kort")?.querySelector("iframe");
    const pa = ljud.getAttribute("aria-pressed") !== "true";
    clearTimeout(ljudForsok);
    if (iframe) kommando(iframe, pa ? "unMute" : "mute");
    satt(ljud, pa);
    sparaLjud(pa);
  }, true);

  // Ingen trailer när kortet är utanför skärmen eller appen ligger i bakgrunden.
  const iakttagare = new IntersectionObserver(([post]) => {
    synlig = post.isIntersecting;
    if (synlig) planera(); else stoppaTrailer();
  }, { threshold: 0.6 });
  iakttagare.observe(spar);
  document.addEventListener("visibilitychange", () => (document.hidden ? stoppaTrailer() : planera()), { signal });
  // Vid sidbyte: stoppa trailern och släpp lyssnarna på window och document.
  document.addEventListener("astro:before-swap", () => {
    stoppaTrailer();
    iakttagare.disconnect();
    slut.abort();
  }, { once: true, signal });
}

document.addEventListener("astro:page-load", () => {
  const sektion = document.querySelector<HTMLElement>("[data-utvalda-prov]");
  if (sektion && !sektion.dataset.init) {
    sektion.dataset.init = "1";
    initProv(sektion);
  }
});
