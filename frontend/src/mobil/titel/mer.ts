// Scrob Mobil – hämtar titelsidans nederdel (trailer, liknande, mer av regissören)
// när sidan visats, och lägger trailerknappen i sidhuvudet.
async function init(): Promise<void> {
  const plats = document.querySelector<HTMLElement>("[data-mer]");
  if (!plats || plats.dataset.init) return;
  plats.dataset.init = "1";
  try {
    const r = await fetch(plats.dataset.mer!, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    plats.innerHTML = await r.text();
    const trailer = plats.querySelector("[data-mer-trailer]");
    const tSlot = document.querySelector("[data-trailer-plats]");
    if (trailer && tSlot) tSlot.append(trailer);
    // titel/trailer.ts förladdar trailern om den finns som fil (eller väntar på den).
    if (trailer) document.dispatchEvent(new CustomEvent("mobil:titeltrailer", { detail: { lank: trailer } }));
  } catch {
    plats.remove(); // Inget att visa; resten av sidan fungerar ändå.
  } finally {
    plats.removeAttribute("aria-busy");
  }
}
document.addEventListener("astro:page-load", init);
