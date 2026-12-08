// Scrob Mobil – Utvalt i Utforska (Utvalda.astro): vilket kort som visas, sidans
// färger och den ljudlösa trailern som tonar fram när man stannar på ett kort.
// YouTube-spelaren tar flera sekunder att ladda på telefonen. Den laddas därför dold nästan
// direkt när kortet stannat, och tonar fram när den spelar, men tidigast VISA_MS efter att
// kortet stannat (så att ett snabbt svep inte blinkar till en trailer).
// Finns trailern som fil på servern (data-fil) spelas den i den gemensamma spelaren (trailer.ts),
// utan YouTubes knappar och titel: den laddas direkt när kortet stannat och börjar spela när
// affischen visats i exakt VISA_FIL_MS. Går filen inte att spela tas YouTube i stället.
// Långtryck på ett kort med trailer (eller knappen) visar trailern i helskärm.
import { ager, helskarm, inbyggdHelskarm, laddaIn, lasKort, sattLjud, spela, spelare, stoppa as stoppaFil } from "./trailer";

const VANTA_MS = 300;
const VISA_FIL_MS = 1500;
const FARG_MS = 2500; // så ofta bakgrundsfärgerna hämtas ur trailern
const VISA_MS = 2500;
const GE_UPP_MS = 9000; // spelar den inte inom så här lång tid (till exempel strömsparläge) tas den bort
const rorelseAv = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function initProv(sektion: HTMLElement): void {
  const spar = sektion.querySelector<HTMLElement>("[data-utvalda]")!;
  const kort = [...spar.querySelectorAll<HTMLElement>(".kort")];
  const staplar = [...sektion.querySelectorAll<HTMLElement>("[data-staplar] span")];
  const ambient = [...sektion.querySelectorAll<HTMLElement>("[data-ambient]")];
  const ambientRot = sektion.querySelector<HTMLElement>(".ambient");
  const dukar = [...sektion.querySelectorAll<HTMLCanvasElement>("[data-ambient-film]")];
  let aktiv = 0;
  let timer = 0;
  let geUpp = 0;
  let visas = 0;
  let stannade = 0; // när kortet stannade (performance.now)
  let synlig = true;
  let fordigOppen = false; // högen i För dig är öppen: den har trailern (fordig.ts)
  const slut = new AbortController();
  const signal = slut.signal;

  // ── Färgerna från trailern ────────────────────────────────────────────────────
  // Medan filen spelar ritas en liten bild av den (innanför de svarta kanterna) med
  // FARG_MS mellanrum. Två dukar turas om och tonar över i varandra, så färgerna glider.
  let fargTimer = 0;
  let duk = 0;
  function fargStart(info: { crop: number[] | null }): void {
    fargStopp();
    if (!ambientRot || dukar.length < 2) return;
    const ta = () => {
      const v = spelare();
      if (v.paused || v.readyState < 2 || !v.videoWidth) return;
      const c = dukar[duk ^ 1];
      const g = c.getContext("2d");
      if (!g) return;
      try {
        if (info.crop) {
          const [x, y, w, h, W] = info.crop;
          const f = v.videoWidth / W;
          g.drawImage(v, x * f, y * f, w * f, h * f, 0, 0, c.width, c.height);
        } else {
          g.drawImage(v, 0, 0, c.width, c.height);
        }
      } catch {
        return;
      }
      duk ^= 1;
      dukar.forEach((d, i) => d.classList.toggle("pa", i === duk));
      ambientRot.classList.add("film");
    };
    ta();
    fargTimer = window.setInterval(ta, FARG_MS);
  }
  function fargStopp(): void {
    clearInterval(fargTimer);
    ambientRot?.classList.remove("film");
    dukar.forEach((d) => d.classList.remove("pa"));
  }

  function stoppaTrailer(): void {
    fargStopp();
    clearTimeout(timer);
    clearTimeout(geUpp);
    clearTimeout(visas);
    for (const k of kort) {
      const v = k.querySelector<HTMLElement>("[data-video]");
      if (v?.firstChild) {
        v.classList.remove("spelar");
        const ruta = v.firstElementChild;
        if (ruta && ager(ruta)) spelare().pause();
        // Bilden tonar ut innan spelaren tas bort (har den flyttats till ett annat kort görs inget).
        setTimeout(() => {
          if (ruta) stoppaFil(ruta);
          ruta?.remove();
        }, 500);
      }
      const ljudKnapp = k.querySelector<HTMLButtonElement>("[data-ljud]");
      if (ljudKnapp) {
        ljudKnapp.hidden = true;
        satt(ljudKnapp, false);
      }
    }
  }

  function startaTrailer(k: HTMLElement): void {
    const nyckel = k.dataset.trailer;
    const v = k.querySelector<HTMLElement>("[data-video]");
    if (!nyckel || !v || rorelseAv() || !synlig || document.hidden || bio.open || fordigOppen) return;
    document.dispatchEvent(new CustomEvent("mobil:trailer", { detail: { kalla: "utvalt" } }));
    if (k.dataset.fil) {
      startaFil(k, v);
      return;
    }
    const q = new URLSearchParams({
      // Ingen loop/playlist: då visar YouTubes mobilspelare knappar för föregående och nästa.
      autoplay: "1", mute: "1", controls: "0", playsinline: "1",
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
    delete v.dataset.startad;
    v.replaceChildren(ruta);
    geUpp = window.setTimeout(() => {
      if (!v.classList.contains("spelar")) stoppaTrailer();
    }, GE_UPP_MS);
  }

  /** Trailern som fil i den gemensamma spelaren: laddas direkt, spelar när affischen visats VISA_FIL_MS. */
  let fortsatt = false; // efter helskärm: samma trailer fortsätter där den var
  function startaFil(k: HTMLElement, v: HTMLElement): void {
    const info = lasKort(k)!;
    const ruta = document.createElement("div");
    ruta.className = "trailer-ruta";
    delete v.dataset.startad;
    v.replaceChildren(ruta);
    const igen = fortsatt;
    fortsatt = false;
    laddaIn(ruta, info, {
      playing: () => {
        if (v.dataset.startad) return;
        v.dataset.startad = "1";
        clearTimeout(geUpp);
        v.classList.add("spelar");
        const knapp = k.querySelector<HTMLButtonElement>("[data-ljud]")!;
        knapp.hidden = false;
        satt(knapp, !spelare().muted);
        fargStart(info);
      },
      ended: () => stoppaTrailer(),
      error: () => {
        // Filen gick inte: YouTube i stället.
        delete k.dataset.fil;
        stoppaTrailer();
        startaTrailer(k);
      },
    }, igen);
    visas = window.setTimeout(() => {
      if (ager(ruta)) void spela();
    }, igen ? 0 : Math.max(0, stannade + VISA_FIL_MS - performance.now()));
    geUpp = window.setTimeout(() => {
      if (!v.classList.contains("spelar")) stoppaTrailer();
    }, VISA_FIL_MS + GE_UPP_MS);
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
    stannade = performance.now();
    // En fil laddas direkt (den visas ändå först efter VISA_FIL_MS); YouTube väntar lite.
    timer = window.setTimeout(() => startaTrailer(kort[aktiv]), kort[aktiv]?.dataset.fil ? 0 : VANTA_MS);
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
      clearTimeout(visas);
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
    const v = iframe.closest<HTMLElement>("[data-video]")!;
    const lage = d.info.playerState;
    if (lage === 0) {
      // Trailern är slut: tona tillbaka till affischen.
      stoppaTrailer();
      return;
    }
    if (lage !== 1 || v.dataset.startad) return;
    v.dataset.startad = "1";
    clearTimeout(geUpp);
    const k = kort[aktiv];
    visas = window.setTimeout(() => {
      if (!iframe.isConnected) return;
      v.classList.add("spelar");
      k.querySelector<HTMLElement>("[data-ljud]")!.hidden = false;
    }, Math.max(0, stannade + VISA_MS - performance.now()));
  }, { signal });

  function satt(ljud: HTMLButtonElement, pa: boolean): void {
    ljud.setAttribute("aria-pressed", String(pa));
    ljud.setAttribute("aria-label", pa ? "Stäng av ljudet" : "Slå på ljudet");
  }

  // Trailern i helskärm: knappen bredvid högtalaren eller ett långtryck på kortet.
  const bio = sektion.querySelector<HTMLDialogElement>("[data-bio]")!;
  function oppnaBio(k: HTMLElement, medLjud: boolean): void {
    const nyckel = k.dataset.trailer;
    if (!nyckel) return;
    // Filen ligger redan i kortet: iPhones egen helskärm direkt, och sedan fortsätter den på kortet.
    const infoFil = lasKort(k);
    const rutaFil = k.querySelector(".trailer-ruta");
    if (infoFil && rutaFil && inbyggdHelskarm(rutaFil, infoFil.start, () => {
      if (spelare().ended) stoppaTrailer();
    })) return;
    stoppaTrailer();
    clearTimeout(stilla);
    bio.querySelector("[data-bio-namn]")!.textContent = k.querySelector("h2")?.textContent?.trim() || k.querySelector<HTMLImageElement>(".logo")?.alt || "";
    const info = lasKort(k);
    if (info) {
      // Samma spelare, stort och med Safaris egna knappar; fortsätter där den var. Stängs den
      // fortsätter trailern på kortet.
      const namn = bio.querySelector("[data-bio-namn]")!.textContent ?? "";
      helskarm(info, namn, () => {
        // Slut i helskärm: affischen; annars fortsätter trailern på kortet.
        fortsatt = !spelare().ended;
        planera();
      });
      return;
    }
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
    bio.showModal();
  }
  bio.addEventListener("close", () => {
    bio.querySelector<HTMLVideoElement>("[data-bio-ruta] video")?.pause();
    bio.querySelector("[data-bio-ruta]")!.replaceChildren();
    planera();
  }, { signal });
  document.addEventListener("mobil:langtryck", (e) => {
    // Långtryck på ett kort med trailer visar trailern i helskärm (i stället för snabbmenyn).
    const k = ((e as CustomEvent).detail.el as HTMLElement).closest<HTMLElement>(".kort[data-trailer]");
    if (!k || !spar.contains(k)) return;
    e.preventDefault();
    // Helskärmen måste öppnas i ett tryck: när fingret släpps.
    const slut = new AbortController();
    const slapp = () => {
      slut.abort();
      oppnaBio(k, false);
    };
    const lyss = { capture: true, signal: AbortSignal.any([signal, slut.signal]) };
    document.addEventListener("touchend", slapp, lyss);
    document.addEventListener("pointerup", (u) => { if (u.pointerType !== "touch") slapp(); }, lyss);
    for (const t of ["touchcancel", "pointercancel"]) document.addEventListener(t, () => slut.abort(), lyss);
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
    const knapp = (e.target as Element).closest<HTMLButtonElement>("[data-ljud]");
    if (!knapp) return;
    e.preventDefault();
    e.stopPropagation();
    const pa = knapp.getAttribute("aria-pressed") !== "true";
    if (knapp.closest<HTMLElement>(".kort")?.dataset.fil) {
      // Valet gäller alla trailers under besöket (även i högen).
      sattLjud(pa);
    } else {
      const iframe = knapp.closest(".kort")?.querySelector("iframe");
      iframe?.contentWindow?.postMessage(JSON.stringify({ event: "command", func: pa ? "unMute" : "mute", args: [] }), "*");
    }
    satt(knapp, pa);
  }, true);

  // Ljudet ändrat någon annanstans (högen, eller första trycket som låste upp ljudet).
  document.addEventListener("mobil:trailerljud", () => {
    const knapp = kort[aktiv]?.querySelector<HTMLButtonElement>("[data-ljud]");
    if (knapp && kort[aktiv].dataset.fil && ager(kort[aktiv])) satt(knapp, !spelare().muted);
  }, { signal });

  // Bara en trailer åt gången: högen i För dig tar över när den öppnas.
  document.addEventListener("mobil:fordig", (e) => {
    fordigOppen = Boolean((e as CustomEvent).detail?.aktiv);
    if (fordigOppen) stoppaTrailer(); else planera();
  }, { signal });
  document.addEventListener("mobil:trailer", (e) => {
    if ((e as CustomEvent).detail?.kalla !== "utvalt") stoppaTrailer();
  }, { signal });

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

// Logotypen: går den inte att ladda visas titeln som text, och är den mörk får den ett ljust
// sken (bilden kommer via vår egen proxy, så den går att läsa i en canvas).
function kollaLogo(img: HTMLImageElement): void {
  const reserv = () => {
    // Först originalet (för SVG-logotyper som hämtades som PNG), sedan titeln som text.
    const annan = img.dataset.reserv;
    if (annan) {
      delete img.dataset.reserv;
      img.addEventListener("error", reserv, { once: true });
      img.addEventListener("load", mat, { once: true });
      img.src = annan;
      return;
    }
    const h2 = img.closest("h2");
    img.closest("a")?.querySelector<HTMLElement>(".titeltext")?.removeAttribute("hidden");
    h2?.classList.remove("har_logo");
    img.remove();
  };
  const mat = () => {
    if (!img.naturalWidth) return reserv();
    try {
      const b = 48;
      const h = Math.max(1, Math.round((b * img.naturalHeight) / img.naturalWidth));
      const c = document.createElement("canvas");
      c.width = b;
      c.height = h;
      const ctx = c.getContext("2d", { willReadFrequently: true })!;
      ctx.drawImage(img, 0, 0, b, h);
      const px = ctx.getImageData(0, 0, b, h).data;
      let summa = 0;
      let antal = 0;
      for (let i = 0; i < px.length; i += 4) {
        if (px[i + 3] < 128) continue;
        summa += 0.2126 * px[i] + 0.7152 * px[i + 1] + 0.0722 * px[i + 2];
        antal++;
      }
      // Nästan tom (TMDB:s PNG-kopia av en SVG blir ibland genomskinlig): visa titeln som text.
      // SVG-originalet hoppas över, för det som inte gick att rita som PNG syns sällan i Safari.
      if (antal < (px.length / 4) * 0.02) {
        delete img.dataset.reserv;
        return reserv();
      }
      // Mörk: ge den ett ljust sken.
      if (summa / antal / 255 < 0.3) img.classList.add("mork");
    } catch {
      // Bilden gick inte att läsa (Safari och SVG): ge den skenet för säkerhets skull.
      img.classList.add("mork");
    }
  };
  img.addEventListener("error", reserv, { once: true });
  if (img.complete) mat(); else img.addEventListener("load", mat, { once: true });
}

document.addEventListener("astro:page-load", () => {
  for (const img of document.querySelectorAll<HTMLImageElement>("[data-utvalda-sektion] img[data-logo]")) kollaLogo(img);
  const sektion = document.querySelector<HTMLElement>("[data-utvalda-sektion]");
  if (sektion && !sektion.dataset.init) {
    sektion.dataset.init = "1";
    initProv(sektion);
  }
});
