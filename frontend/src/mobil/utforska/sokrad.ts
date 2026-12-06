// Scrob Mobil – Utforska: sökfältet är dolt från början och fälls ut när man
// drar nedåt högst upp på sidan, eller när man scrollar tillbaka uppåt efter att ha
// varit längre ner. Då får Utvalt mer plats när man kommer till fliken.
const DRAG_PX = 36; // så långt man ska dra nedåt högst upp
const NERE_PX = 240; // så långt ner man ska ha varit innan en scroll uppåt visar fältet

function initSokrad(rad: HTMLElement): void {
  const slut = new AbortController();
  const signal = slut.signal;
  const lank = rad.querySelector<HTMLAnchorElement>("a")!;
  let startY: number | null = null;
  let senast = window.scrollY;
  let varNere = false;

  function visa(): void {
    if (rad.classList.contains("visas")) return;
    if (window.scrollY > 0) {
      // Längre ner: fäll ut direkt och flytta sidan lika mycket, så att det man tittar på
      // står still (fältet syns när man kommer upp).
      const fore = rad.offsetHeight;
      const y0 = window.scrollY;
      rad.classList.add("direkt", "visas");
      // Webbläsare med scroll anchoring flyttar redan sidan själva; ta bara resten.
      const kvar = rad.offsetHeight - fore - (window.scrollY - y0);
      if (kvar > 0) window.scrollBy(0, kvar);
      requestAnimationFrame(() => rad.classList.remove("direkt"));
    } else {
      rad.classList.add("visas");
    }
    lank.removeAttribute("tabindex");
    slut.abort(); // fältet stannar framme tills man lämnar sidan
  }

  window.addEventListener("touchstart", (e) => {
    startY = window.scrollY <= 0 ? e.touches[0].clientY : null;
  }, { passive: true, signal });
  window.addEventListener("touchmove", (e) => {
    if (startY !== null && window.scrollY <= 0 && e.touches[0].clientY - startY > DRAG_PX) visa();
  }, { passive: true, signal });
  window.addEventListener("scroll", () => {
    const y = window.scrollY;
    if (y > NERE_PX) varNere = true;
    if (varNere && y < senast - 4) visa();
    senast = y;
  }, { passive: true, signal });
  document.addEventListener("astro:before-swap", () => slut.abort(), { once: true, signal });
}

document.addEventListener("astro:page-load", () => {
  const rad = document.querySelector<HTMLElement>("[data-sokrad]");
  if (rad && !rad.dataset.init) {
    rad.dataset.init = "1";
    initSokrad(rad);
  }
});
