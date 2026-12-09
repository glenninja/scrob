// Scrob Mobile – fetches the lower part of the title page (trailer, similar, more from the director)
// once the page is shown, and puts the trailer button in the page header.
async function init(): Promise<void> {
  const slot = document.querySelector<HTMLElement>("[data-more]");
  if (!slot || slot.dataset.init) return;
  slot.dataset.init = "1";
  try {
    const r = await fetch(slot.dataset.more!, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    slot.innerHTML = await r.text();
    const trailer = slot.querySelector("[data-more-trailer]");
    const tSlot = document.querySelector("[data-trailer-slot]");
    if (trailer && tSlot) tSlot.append(trailer);
    // title/trailer.ts preloads the trailer if it exists as a file (or waits for it).
    if (trailer) document.dispatchEvent(new CustomEvent("mobile:title-trailer", { detail: { link: trailer } }));
  } catch {
    slot.remove(); // Nothing to show; the rest of the page works anyway.
  } finally {
    slot.removeAttribute("aria-busy");
  }
}
document.addEventListener("astro:page-load", init);
