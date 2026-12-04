// Scrob Mobil – paneler som dras ner för att stängas (Q6). Gäller öppna
// <dialog data-dra>. Panelen följer fingret; släpps den långt nog ner, eller
// med fart nedåt, stängs den. Annars glider den tillbaka.
const GRANS_PX = 90;
const FART = 0.6; // px per ms

let panel: HTMLDialogElement | null = null;
let startY = 0;
let startT = 0;
let dy = 0;

document.addEventListener("touchstart", (e) => {
  const d = (e.target as Element).closest<HTMLDialogElement>("dialog[data-dra][open]");
  // Bara när panelens innehåll inte självt är scrollat.
  if (!d || e.touches.length !== 1 || d.scrollTop > 0) return;
  panel = d;
  startY = e.touches[0].clientY;
  startT = performance.now();
  dy = 0;
}, { passive: true });

document.addEventListener("touchmove", (e) => {
  if (!panel) return;
  dy = Math.max(0, e.touches[0].clientY - startY);
  if (dy > 0) {
    panel.style.transition = "none";
    panel.style.transform = `translateY(${dy}px)`;
  }
}, { passive: true });

function slapp(): void {
  if (!panel) return;
  const d = panel;
  panel = null;
  const fart = dy / Math.max(1, performance.now() - startT);
  d.style.transition = "";
  if (dy > GRANS_PX || (dy > 24 && fart > FART)) {
    d.style.transform = "";
    d.close();
  } else {
    d.style.transform = "";
  }
  dy = 0;
}
document.addEventListener("touchend", slapp);
document.addEventListener("touchcancel", slapp);
