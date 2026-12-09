// Scrob Mobile – panels that are dragged down to close (Q6). Applies to open
// <dialog data-draggable>. The panel follows the finger; if it is released far
// enough down, or with downward speed, it closes. Otherwise it slides back.
const THRESHOLD_PX = 90;
const SPEED = 0.6; // px per ms

let panel: HTMLDialogElement | null = null;
let startY = 0;
let startT = 0;
let dy = 0;

document.addEventListener("touchstart", (e) => {
  const d = (e.target as Element).closest<HTMLDialogElement>("dialog[data-draggable][open]");
  // Only when the panel's content is not itself scrolled.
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

function release(): void {
  if (!panel) return;
  const d = panel;
  panel = null;
  const speed = dy / Math.max(1, performance.now() - startT);
  d.style.transition = "";
  d.style.transform = "";
  if (dy > THRESHOLD_PX || (dy > 24 && speed > SPEED)) d.close();
  dy = 0;
}
document.addEventListener("touchend", release);
document.addEventListener("touchcancel", release);
