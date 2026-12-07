// Scrob Mobil – Utvalt i Utforska (Utvalda.astro): vilket kort som visas, sidans
// färger och den ljudlösa trailern som tonar fram när man stannar på ett kort.
// YouTube-spelaren tar flera sekunder att ladda på telefonen. Den laddas därför dold nästan
// direkt när kortet stannat, och tonar fram när den spelar, men tidigast VISA_MS efter att
// kortet stannat (så att ett snabbt svep inte blinkar till en trailer).
// Finns trailern som fil på servern (data-fil) spelas den i en egen <video>, utan YouTubes
// knappar och titel; går den inte att spela tas YouTube i stället.
const VANTA_MS = 300;
const VISA_MS = 2500;
const GE_UPP_MS = 9000; // spelar den inte inom så här lång tid (till exempel strömsparläge) tas den bort
const rorelseAv = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function initProv(sektion: HTMLElement): void {
  const spar = sektion.querySelector<HTMLElement>("[data-utvalda]")!;
  const kort = [...spar.querySelectorAll<HTMLElement>(".kort")];
  const staplar = [...sektion.querySelectorAll<HTMLElement>("[data-staplar] span")];
  const ambient = [...sektion.querySelectorAll<HTMLElement>("[data-ambient]")];
  let aktiv = 0;
  let timer = 0;
  let geUpp = 0;
  let visas = 0;
  let stannade = 0; // när kortet stannade (performance.now)
  let synlig = true;
  let fordigOppen = false; // högen i För dig är öppen: den har trailern (fordig.ts)
  const slut = new AbortController();
  const signal = slut.signal;

  function stoppaTrailer(): void {
    clearTimeout(timer);
    clearTimeout(geUpp);
    clearTimeout(visas);
    for (const k of kort) {
      const v = k.querySelector<HTMLElement>("[data-video]");
      if (v?.firstChild) {
        v.classList.remove("spelar");
        const ruta = v.firstElementChild;
        const film = ruta?.querySelector("video");
        if (film) {
          film.pause();
          film.dataset.stoppad = "1";
        }
        setTimeout(() => {
          ruta?.remove();
          if (film) {
            film.removeAttribute("src");
            film.load(); // släpper filen
          }
        }, 500);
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

  /** Trailern som egen fil: ljudlös, tonar fram när den spelar och tidigast VISA_MS efter stoppet. */
  function startaFil(k: HTMLElement, v: HTMLElement): void {
    const film = document.createElement("video");
    film.muted = true;
    film.playsInline = true;
    film.autoplay = true;
    film.preload = "auto";
    film.disablePictureInPicture = true;
    film.setAttribute("playsinline", "");
    film.setAttribute("muted", "");
    film.tabIndex = -1;
    film.src = `${k.dataset.fil}#t=4`;
    film.addEventListener("playing", () => {
      if (v.dataset.startad || film.dataset.stoppad) return;
      v.dataset.startad = "1";
      clearTimeout(geUpp);
      visas = window.setTimeout(() => {
        if (!film.isConnected || film.dataset.stoppad) return;
        v.classList.add("spelar");
        k.querySelector<HTMLElement>("[data-ljud]")!.hidden = false;
      }, Math.max(0, stannade + VISA_MS - performance.now()));
    });
    film.addEventListener("ended", () => {
      if (!film.dataset.stoppad) stoppaTrailer();
    });
    // autoplay räcker inte alltid i Safari (till exempel direkt efter ett svep): starta själv också.
    film.addEventListener("canplay", () => {
      if (film.paused && !film.dataset.stoppad && film.isConnected) film.play().catch(() => { /* GE_UPP_MS städar */ });
    }, { once: true });
    film.addEventListener("error", () => {
      if (film.dataset.stoppad || !film.isConnected) return;
      // Filen gick inte: YouTube i stället.
      delete k.dataset.fil;
      stoppaTrailer();
      startaTrailer(k);
    });
    const ruta = document.createElement("div");
    ruta.className = "trailer-ruta";
    ruta.append(film);
    delete v.dataset.startad;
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
    stannade = performance.now();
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
    stoppaTrailer();
    clearTimeout(stilla);
    bio.querySelector("[data-bio-namn]")!.textContent = k.querySelector("h2")?.textContent?.trim() || k.querySelector<HTMLImageElement>(".logo")?.alt || "";
    if (k.dataset.fil) {
      // Safaris egna knappar (inte YouTubes); helskärm går via dem.
      const film = document.createElement("video");
      film.src = k.dataset.fil;
      film.controls = true;
      film.playsInline = true;
      film.setAttribute("playsinline", "");
      film.muted = !medLjud;
      film.addEventListener("error", () => {
        if (!film.isConnected) return;
        delete k.dataset.fil;
        bio.close();
      });
      film.addEventListener("ended", () => bio.close());
      bio.querySelector("[data-bio-ruta]")!.replaceChildren(film);
      bio.showModal();
      film.play().catch(() => {
        film.muted = true;
        film.play().catch(() => { /* knapparna finns */ });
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
    const film = ljud.closest(".kort")?.querySelector<HTMLVideoElement>("[data-video] video");
    if (film) film.muted = !pa;
    iframe?.contentWindow?.postMessage(JSON.stringify({ event: "command", func: pa ? "unMute" : "mute", args: [] }), "*");
    satt(ljud, pa);
  }, true);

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
