// Scrob Mobil – spelar trailern i appen (TrailerSpelare.astro). Länken går
// fortfarande till YouTube, så den fungerar även utan skript.
function oppna(lank: HTMLAnchorElement, e: Event): void {
  const dialog = document.querySelector<HTMLDialogElement>("[data-trailerspelare]");
  const ruta = dialog?.querySelector<HTMLElement>("[data-trailer-ruta]");
  const id = lank.dataset.trailer;
  if (!dialog || !ruta || !id) return;
  e.preventDefault();
  const iframe = document.createElement("iframe");
  const q = new URLSearchParams({ autoplay: "1", playsinline: "1", rel: "0", modestbranding: "1" });
  iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(id)}?${q}`;
  iframe.title = lank.dataset.trailerNamn || "Trailer";
  iframe.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture";
  iframe.allowFullscreen = true;
  iframe.referrerPolicy = "strict-origin-when-cross-origin";
  ruta.replaceChildren(iframe);
  dialog.querySelector("[data-trailer-namn]")!.textContent = lank.dataset.trailerNamn || "Trailer";
  dialog.querySelector<HTMLAnchorElement>("[data-trailer-extern]")!.href = lank.href;
  dialog.showModal();
}

function init(): void {
  const dialog = document.querySelector<HTMLDialogElement>("[data-trailerspelare]");
  if (!dialog || dialog.dataset.init) return;
  dialog.dataset.init = "1";
  // Ljudet ska sluta när panelen stängs.
  dialog.addEventListener("close", () => dialog.querySelector("[data-trailer-ruta]")?.replaceChildren());
  // Tryck utanför panelen stänger den.
  dialog.addEventListener("click", (e) => e.target === dialog && dialog.close());
}

document.addEventListener("click", (e) => {
  const lank = (e.target as Element).closest?.<HTMLAnchorElement>("a[data-trailer]");
  if (lank) oppna(lank, e);
});
document.addEventListener("astro:page-load", init);
