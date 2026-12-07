// Scrob Mobil – begäran till Radarr och Sonarr (B1–B3). Ersätter Seerr.
// Knappar med data-begar öppnar panelen. Status (Begärd, Väntar på release,
// Hämtas 42 %) hämtas när sidan visats och uppdateras medan något hämtas.
import "./drapanel";
import { visaToast } from "./toast";
import type { BegaranPanel, BegaranStatus, SasongsVal } from "./api";

const UPPDATERA_MS = 15_000;

function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let text = "";
    try {
      text = (await res.json()).detail ?? "";
    } catch { /* inget */ }
    throw new Error(typeof text === "string" && text ? text : String(res.status));
  }
  return res.json();
}

// ── Knapparnas etikett (B3) ──────────────────────────────────────────────────

export function etikett(s: BegaranStatus, tom = "Begär", vantar = "Väntar på release"): string {
  switch (s.steg) {
    case "begard": return "Begärd";
    case "vantar": return vantar;
    case "hamtas": return s.procent != null ? `Hämtas ${s.procent} %` : "Hämtas";
    case "klar": return "Nedladdad";
    default: return tom;
  }
}

function lageText(s: BegaranStatus, tjanst: string): string {
  switch (s.steg) {
    case "begard": return `Begärd i ${tjanst}. Den letas efter men har inte hittats än.`;
    case "vantar": return `Begärd i ${tjanst}. Väntar på release.`;
    case "hamtas": return `Hämtas: <strong>${s.procent ?? 0} %</strong>${s.kvar ? `, ${esc(s.kvar)} kvar` : ""}.`;
    case "klar": return tjanst === "Sonarr"
      ? "Allt som är begärt är nedladdat. Välj fler säsonger nedan."
      : "Nedladdad. Den syns i Jellyfin efter nästa genomsökning.";
    default: return "";
  }
}

function knappar(typ: string, tmdb: string): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>(`[data-begar][data-typ="${typ}"][data-tmdb="${tmdb}"]`)];
}

function visa(typ: string, tmdb: string, s: BegaranStatus): void {
  for (const k of knappar(typ, tmdb)) {
    // En serie där allt begärt är nedladdat kan fortfarande få fler säsonger.
    if (s.steg === "klar" && typ === "serie") {
      k.dataset.steg = "ingen";
      const et = k.querySelector<HTMLElement>("[data-etikett]");
      if (et) et.textContent = k.dataset.tom ?? "Begär";
      continue;
    }
    k.dataset.steg = s.steg;
    k.style.setProperty("--pct", String(s.procent ?? 0));
    const et = k.querySelector<HTMLElement>("[data-etikett]");
    if (et) et.textContent = etikett(s, k.dataset.tom, k.dataset.vantar);
  }
  document.dispatchEvent(new CustomEvent("mobil:begaran", { detail: { typ, tmdb, status: s } }));
}

const timers = new Map<string, number>();

async function uppdatera(typ: string, tmdb: string): Promise<void> {
  const n = `${typ}:${tmdb}`;
  clearTimeout(timers.get(n));
  try {
    const svar = await json<{ konfigurerad: boolean; status: BegaranStatus }>(
      await fetch(`/api/proxy/mobil/begaran/${typ}/${tmdb}/status`, { credentials: "same-origin" }),
    );
    if (!svar.konfigurerad || !knappar(typ, tmdb).length) return;
    visa(typ, tmdb, svar.status);
    if (svar.status.steg === "hamtas" || svar.status.steg === "begard") {
      timers.set(n, window.setTimeout(() => {
        if (document.visibilityState === "visible") void uppdatera(typ, tmdb);
      }, UPPDATERA_MS));
    }
  } catch {
    /* Status är en bonus; knappen fungerar ändå. */
  }
}

// ── Panelen (B1, B2) ─────────────────────────────────────────────────────────

async function skickaBegaran(
  typ: string, tmdb: string,
  val: { profil: number | null; rotmapp: string | null; sasonger?: SasongsVal; valda?: number[] },
): Promise<{ ny: boolean; status: BegaranStatus }> {
  return json(await fetch("/api/proxy/mobil/begaran", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({ typ, tmdb_id: Number(tmdb), sasonger: "alla", valda: [], ...val }),
  }));
}

/**
 * Begäran från högen i För dig (svep uppåt). En film begärs direkt med samma kvalitet och
 * mapp som förra gången. En serie, eller en film utan sparat val, öppnar panelen.
 * Svarar true när begäran gått iväg och false när den avbröts eller misslyckades.
 */
export async function begarFranHog(typ: string, tmdb: string, namn: string): Promise<boolean> {
  if (typ === "film") {
    try {
      const d = await json<BegaranPanel>(await fetch(`/api/proxy/mobil/begaran/${typ}/${tmdb}`, { credentials: "same-origin" }));
      const f = d.forval;
      if (d.konfigurerad && !d.finns && f?.profil != null && f.rotmapp) {
        const svar = await skickaBegaran(typ, tmdb, { profil: f.profil, rotmapp: f.rotmapp });
        const profil = d.profiler?.find((p) => p.id === f.profil)?.namn;
        visa(typ, tmdb, svar.status);
        visaToast(profil ? `${namn} är begärd i ${profil}` : `${namn} är begärd`);
        return true;
      }
    } catch (e) {
      visaToast(`Begäran gick inte iväg: ${(e as Error).message}`);
      return false;
    }
  }
  return new Promise((klar) => void oppnaPanel(typ, tmdb, namn, klar));
}

/** Ångra en begäran från högen. Svarar false om den inte gick att ångra (till exempel redan på väg ner). */
export async function angraBegaran(typ: string, tmdb: string, namn: string): Promise<boolean> {
  try {
    await json(await fetch(`/api/proxy/mobil/begaran/${typ}/${tmdb}`, { method: "DELETE", credentials: "same-origin" }));
    visa(typ, tmdb, { steg: "ingen" });
    return true;
  } catch (e) {
    visaToast(`Det gick inte att ångra begäran för ${namn}: ${(e as Error).message}`);
    return false;
  }
}

interface Lage {
  typ: string;
  tmdb: string;
  namn: string;
  data: BegaranPanel | null;
  profil: number | null;
  rotmapp: string | null;
  sasonger: SasongsVal;
  valda: Set<number>;
  /** Anropas en gång: true när begäran gått iväg, false när panelen stängs utan begäran. */
  klar?: (ok: boolean) => void;
}
let lage: Lage | null = null;

function avsluta(l: Lage | null, ok: boolean): void {
  const f = l?.klar;
  if (!l || !f) return;
  l.klar = undefined;
  f(ok);
}

const panel = () => document.querySelector<HTMLDialogElement>("[data-begaranpanel]");

function rita(): void {
  const p = panel();
  if (!p || !lage) return;
  const ruta = p.querySelector<HTMLElement>("[data-begaran-innehall]")!;
  const skicka = p.querySelector<HTMLButtonElement>("[data-begaran-skicka]")!;
  const d = lage.data;
  if (!d) {
    ruta.innerHTML = '<p class="b-tom">Hämtar …</p>';
    skicka.disabled = true;
    return;
  }
  if (!d.konfigurerad) {
    ruta.innerHTML = `<p class="b-fel">${d.tjanst} är inte inställt än. Lägg in adress och API-nyckel i gamla Scrob under <a href="/connections" data-astro-reload>Anslutningar</a>.</p>`;
    skicka.disabled = true;
    return;
  }
  const delar: string[] = [];
  const lageHtml = d.status ? lageText(d.status, d.tjanst) : "";
  if (lageHtml) delar.push(`<p class="b-lage">${lageHtml}</p>`);

  const profiler = d.profiler ?? [];
  delar.push('<p class="b-rubrik" id="b-kval">Kvalitet</p><div class="b-val" role="group" aria-labelledby="b-kval">');
  for (const pr of profiler) {
    delar.push(`<button type="button" data-profil="${pr.id}" aria-pressed="${pr.id === lage.profil}">${esc(pr.namn)}</button>`);
  }
  delar.push("</div>");

  const mappar = d.rotmappar ?? [];
  if (mappar.length > 1) {
    delar.push('<p class="b-rubrik" id="b-mapp">Mapp</p><div class="b-val" role="group" aria-labelledby="b-mapp">');
    for (const m of mappar) {
      const ledigt = m.ledigt_gb != null ? `<small>${m.ledigt_gb >= 1000 ? `${(m.ledigt_gb / 1000).toFixed(1).replace(".", ",")} TB` : `${m.ledigt_gb} GB`} ledigt</small>` : "";
      delar.push(`<button type="button" data-rotmapp="${esc(m.sokvag)}" aria-pressed="${m.sokvag === lage.rotmapp}">${esc(m.sokvag)}${ledigt}</button>`);
    }
    delar.push("</div>");
  }

  if (lage.typ === "serie") {
    const s = d.sasonger ?? [];
    delar.push('<p class="b-rubrik" id="b-sas">Säsonger</p><div class="b-val" role="group" aria-labelledby="b-sas">');
    for (const [v, text] of [["alla", "Alla"], ["kommande", "Bara kommande"], ["valda", "Välj"]] as const) {
      delar.push(`<button type="button" data-sasongsval="${v}" aria-pressed="${lage.sasonger === v}">${text}</button>`);
    }
    delar.push("</div>");
    if (lage.sasonger === "valda" && s.length) {
      delar.push('<div class="b-val b-sasonger" role="group" aria-label="Välj säsonger">');
      for (const x of s) {
        const sub = x.bevakad
          ? (x.avsnitt && x.filer >= x.avsnitt ? "Klar" : "Begärd")
          : x.avsnitt ? `${x.avsnitt} avsn.` : "";
        const pa = x.bevakad || lage.valda.has(x.nummer);
        delar.push(`<button type="button" data-sasong="${x.nummer}" aria-pressed="${pa}"${x.bevakad ? " disabled" : ""} aria-label="Säsong ${x.nummer}${sub ? `, ${sub}` : ""}">S${x.nummer}${sub ? `<small>${sub}</small>` : ""}</button>`);
      }
      delar.push("</div>");
    }
  }
  ruta.innerHTML = delar.join("");

  const nyaSasonger = lage.typ !== "serie" || lage.sasonger !== "valda" || lage.valda.size > 0;
  skicka.disabled = lage.profil == null || !lage.rotmapp || !nyaSasonger;
  skicka.textContent = d.finns ? (lage.typ === "serie" ? "Begär säsonger" : "Sök igen") : "Begär";
}

async function oppna(k: HTMLElement): Promise<void> {
  await oppnaPanel(k.dataset.typ!, k.dataset.tmdb!, k.dataset.namn ?? "");
}

async function oppnaPanel(typ: string, tmdb: string, namn: string, klar?: (ok: boolean) => void): Promise<void> {
  const p = panel();
  if (!p) {
    klar?.(false);
    return;
  }
  avsluta(lage, false);
  lage = { typ, tmdb, namn, data: null, profil: null, rotmapp: null, sasonger: "alla", valda: new Set(), klar };
  if (!p.dataset.lyssnar) {
    p.dataset.lyssnar = "1";
    p.addEventListener("close", () => avsluta(lage, false));
  }
  const mitt = lage;
  p.querySelector("[data-begaran-namn]")!.textContent = mitt.namn || "Begär";
  rita();
  p.showModal();
  try {
    const d = await json<BegaranPanel>(
      await fetch(`/api/proxy/mobil/begaran/${mitt.typ}/${mitt.tmdb}`, { credentials: "same-origin" }),
    );
    if (lage !== mitt) return;
    mitt.data = d;
    mitt.profil = d.forval?.profil ?? null;
    mitt.rotmapp = d.forval?.rotmapp ?? null;
    mitt.sasonger = d.forval?.sasonger ?? "alla";
    rita();
    if (d.status) visa(mitt.typ, mitt.tmdb, d.status);
  } catch (e) {
    if (lage !== mitt) return;
    p.querySelector("[data-begaran-innehall]")!.innerHTML =
      `<p class="b-fel">Det gick inte att nå ${mitt.typ === "film" ? "Radarr" : "Sonarr"}: ${esc((e as Error).message)}. Försök igen om en stund.</p>`;
  }
}

async function skicka(p: HTMLDialogElement): Promise<void> {
  const l = lage;
  if (!l?.data) return;
  const knapp = p.querySelector<HTMLButtonElement>("[data-begaran-skicka]")!;
  knapp.disabled = true;
  knapp.textContent = "Skickar …";
  try {
    if (l.klar) {
      // Från högen i För dig: högens egen Ångra-knapp gäller, så rutan visar bara beskedet.
      const svar = await skickaBegaran(l.typ, l.tmdb, { profil: l.profil, rotmapp: l.rotmapp, sasonger: l.sasonger, valda: [...l.valda] });
      avsluta(l, true);
      p.close();
      visa(l.typ, l.tmdb, svar.status);
      visaToast(`${l.namn} är begärd`);
      return;
    }
    const svar = await json<{ ny: boolean; status: BegaranStatus }>(await fetch("/api/proxy/mobil/begaran", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        typ: l.typ, tmdb_id: Number(l.tmdb), profil: l.profil, rotmapp: l.rotmapp,
        sasonger: l.sasonger, valda: [...l.valda],
      }),
    }));
    avsluta(l, true);
    p.close();
    visa(l.typ, l.tmdb, svar.status);
    void uppdatera(l.typ, l.tmdb);
    visaToast(
      `${l.namn} är begärd`,
      svar.ny ? async () => {
        try {
          await json(await fetch(`/api/proxy/mobil/begaran/${l.typ}/${l.tmdb}`, { method: "DELETE", credentials: "same-origin" }));
          visa(l.typ, l.tmdb, { steg: "ingen" });
          visaToast(`Begäran för ${l.namn} togs bort`);
        } catch (e) {
          visaToast(`Det gick inte att ångra: ${(e as Error).message}`);
        }
      } : undefined,
    );
  } catch (e) {
    rita();
    visaToast(`Begäran gick inte iväg: ${(e as Error).message}`);
  }
}

document.addEventListener("click", (e) => {
  const t = e.target as Element;
  const k = t.closest<HTMLElement>("[data-begar]");
  if (k) {
    void oppna(k);
    return;
  }
  const p = t.closest<HTMLDialogElement>("[data-begaranpanel]");
  if (!p || !lage) return;
  if (t === p) {
    p.close();
    return;
  }
  const b = t.closest<HTMLButtonElement>("button");
  if (!b || b.disabled) return;
  if (b.dataset.profil) lage.profil = Number(b.dataset.profil);
  else if (b.dataset.rotmapp) lage.rotmapp = b.dataset.rotmapp;
  else if (b.dataset.sasongsval) lage.sasonger = b.dataset.sasongsval as SasongsVal;
  else if (b.dataset.sasong) {
    const n = Number(b.dataset.sasong);
    if (lage.valda.has(n)) lage.valda.delete(n);
    else lage.valda.add(n);
  } else if (b.hasAttribute("data-begaran-skicka")) {
    void skicka(p);
    return;
  } else return;
  rita();
});

document.addEventListener("astro:page-load", () => {
  const sett = new Set<string>();
  for (const k of document.querySelectorAll<HTMLElement>("[data-begar]")) {
    if (!k.dataset.tmdb) continue; // snabbmenyns knapp fylls i när menyn öppnas
    const n = `${k.dataset.typ}:${k.dataset.tmdb}`;
    if (sett.has(n)) continue;
    sett.add(n);
    void uppdatera(k.dataset.typ!, k.dataset.tmdb!);
  }
});

document.addEventListener("astro:before-swap", () => {
  for (const t of timers.values()) clearTimeout(t);
  timers.clear();
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  for (const n of timers.keys()) {
    const [typ, tmdb] = n.split(":");
    void uppdatera(typ, tmdb);
  }
});
