// Scrob Mobile – Explore: the search field is hidden at first and slides out when you
// pull down at the top of the page, or when you scroll back up after having been
// further down. That gives Featured more room when you arrive at the tab.
const DRAG_PX = 36; // how far to pull down at the top
const DOWN_PX = 240; // how far down you must have been before scrolling up shows the field

function initSearchBar(bar: HTMLElement): void {
  const end = new AbortController();
  const signal = end.signal;
  const link = bar.querySelector<HTMLAnchorElement>("a")!;
  let startY: number | null = null;
  let last = window.scrollY;
  let wasDown = false;

  function show(): void {
    if (bar.classList.contains("shown")) return;
    if (window.scrollY > 0) {
      // Further down: slide out immediately and move the page by the same amount, so that what
      // you are looking at stays still (the field shows when you get to the top).
      const before = bar.offsetHeight;
      const y0 = window.scrollY;
      bar.classList.add("instant", "shown");
      // Browsers with scroll anchoring already move the page themselves; take only the rest.
      const rest = bar.offsetHeight - before - (window.scrollY - y0);
      if (rest > 0) window.scrollBy(0, rest);
      requestAnimationFrame(() => bar.classList.remove("instant"));
    } else {
      bar.classList.add("shown");
    }
    link.removeAttribute("tabindex");
    end.abort(); // the field stays out until you leave the page
  }

  window.addEventListener("touchstart", (e) => {
    startY = window.scrollY <= 0 ? e.touches[0].clientY : null;
  }, { passive: true, signal });
  window.addEventListener("touchmove", (e) => {
    if (startY !== null && window.scrollY <= 0 && e.touches[0].clientY - startY > DRAG_PX) show();
  }, { passive: true, signal });
  window.addEventListener("scroll", () => {
    const y = window.scrollY;
    if (y > DOWN_PX) wasDown = true;
    if (wasDown && y < last - 4) show();
    last = y;
  }, { passive: true, signal });
  document.addEventListener("astro:before-swap", () => end.abort(), { once: true, signal });
}

document.addEventListener("astro:page-load", () => {
  const bar = document.querySelector<HTMLElement>("[data-search-bar]");
  if (bar && !bar.dataset.init) {
    bar.dataset.init = "1";
    initSearchBar(bar);
  }
});
