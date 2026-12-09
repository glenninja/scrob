// Scrob Mobil – titelsidan i webbläsaren: byte av säsong (flikar med pilar).
function initSasonger(sek: HTMLElement): void {
  const flikar = [...sek.querySelectorAll<HTMLButtonElement>("[data-sasong-flik]")];
  const valj = (f: HTMLButtonElement, fokus = false) => {
    for (const x of flikar) {
      const pa = x === f;
      x.setAttribute("aria-selected", String(pa));
      x.tabIndex = pa ? 0 : -1;
      const panel = document.getElementById(x.getAttribute("aria-controls")!);
      if (panel) panel.hidden = !pa;
    }
    f.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (fokus) f.focus();
  };
  flikar.forEach((f, i) => {
    f.addEventListener("click", () => valj(f));
    f.addEventListener("keydown", (e) => {
      let steg = 0;
      if (e.key === "ArrowRight") steg = 1;
      else if (e.key === "ArrowLeft") steg = -1;
      if (steg) valj(flikar[(i + steg + flikar.length) % flikar.length], true);
    });
  });
}

document.addEventListener("astro:page-load", () => {
  const sek = document.querySelector<HTMLElement>("[data-sasonger]");
  if (sek && !sek.dataset.init) {
    sek.dataset.init = "1";
    initSasonger(sek);
  }
});
