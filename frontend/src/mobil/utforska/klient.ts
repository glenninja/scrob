// Scrob Mobil – Utforska i webbläsaren: staplarna i Utvalt följer svepet.
function initUtvalda(spar: HTMLElement): void {
  const staplar = [...(spar.parentElement?.querySelectorAll<HTMLElement>("[data-staplar] span") ?? [])];
  if (staplar.length < 2) return;
  let ram = 0;
  spar.addEventListener("scroll", () => {
    cancelAnimationFrame(ram);
    ram = requestAnimationFrame(() => {
      const i = Math.round(spar.scrollLeft / Math.max(1, spar.scrollWidth / staplar.length));
      staplar.forEach((s, j) => s.classList.toggle("pa", j === Math.min(i, staplar.length - 1)));
    });
  }, { passive: true });
}

document.addEventListener("astro:page-load", () => {
  const spar = document.querySelector<HTMLElement>("[data-utvalda]");
  if (spar && !spar.dataset.init) {
    spar.dataset.init = "1";
    initUtvalda(spar);
  }
});
