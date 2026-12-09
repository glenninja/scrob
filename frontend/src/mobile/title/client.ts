// Scrob Mobile – the title page in the browser: switching season (tabs with arrows).
function initSeasons(section: HTMLElement): void {
  const tabs = [...section.querySelectorAll<HTMLButtonElement>("[data-season-tab]")];
  const select = (t: HTMLButtonElement, focus = false) => {
    for (const x of tabs) {
      const on = x === t;
      x.setAttribute("aria-selected", String(on));
      x.tabIndex = on ? 0 : -1;
      const panel = document.getElementById(x.getAttribute("aria-controls")!);
      if (panel) panel.hidden = !on;
    }
    t.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (focus) t.focus();
  };
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => select(t));
    t.addEventListener("keydown", (e) => {
      let step = 0;
      if (e.key === "ArrowRight") step = 1;
      else if (e.key === "ArrowLeft") step = -1;
      if (step) select(tabs[(i + step + tabs.length) % tabs.length], true);
    });
  });
}

document.addEventListener("astro:page-load", () => {
  const section = document.querySelector<HTMLElement>("[data-seasons]");
  if (section && !section.dataset.init) {
    section.dataset.init = "1";
    initSeasons(section);
  }
});
