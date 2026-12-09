// Scrob Mobil – sök i webbläsaren (U6). Söker medan man skriver och sparar
// de senaste sökningarna i localStorage på telefonen.
import { bild, titelLank } from "./api";
import { statusText } from "./format";

interface Traff {
  typ: "film" | "serie";
  tmdb_id: number;
  titel: string;
  ar: number | null;
  affisch: string | null;
  status: string | null;
  att_se: boolean;
  sett: boolean;
}
interface PersonTraff { id: number; namn: string; bild: string | null; kand_for: string[]; yrke: string | null }

const NYCKEL = "mobil:sok:senaste";
const MAX_SENASTE = 8;
const MAX_FORSLAG = 8;

const senaste = (): string[] => {
  try { return JSON.parse(localStorage.getItem(NYCKEL) || "[]"); } catch { return []; }
};
function sparaSenaste(q: string): void {
  const lista = [q, ...senaste().filter((x) => x.toLowerCase() !== q.toLowerCase())].slice(0, MAX_SENASTE);
  localStorage.setItem(NYCKEL, JSON.stringify(lista));
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, klass?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (klass) e.className = klass;
  if (text) e.textContent = text;
  return e;
}

function tumme(src: string | null, rund = false): HTMLElement {
  const t = el("span", rund ? "tumme rund" : "tumme");
  if (src) {
    const img = el("img");
    img.src = src;
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    t.append(img);
  }
  return t;
}

const YRKE: Record<string, string> = { Acting: "Skådespelare", Directing: "Regissör", Writing: "Manus", Production: "Producent" };

function rad(href: string, tum: HTMLElement, titel: string, under: (string | HTMLElement)[]): HTMLLIElement {
  const li = el("li");
  const a = el("a", "rad");
  a.href = href;
  const meta = el("span", "meta");
  meta.append(el("span", "t", titel));
  const s = el("span", "s");
  under.forEach((u, i) => {
    if (i) s.append(", ");
    s.append(u);
  });
  meta.append(s);
  a.append(tum, meta);
  li.append(a);
  return li;
}

function titelRad(t: Traff): HTMLLIElement {
  const typNamn = t.typ === "film" ? "Film" : "Serie";
  const under: (string | HTMLElement)[] = [t.ar ? `${typNamn} ${t.ar}` : typNamn];
  const st = statusText(t.status);
  if (st) under.push(el("span", t.status === "jellyfin" ? "jf" : "", st.charAt(0).toLowerCase() + st.slice(1)));
  else if (t.sett) under.push("sedd");
  if (t.att_se) under.push("i Att se");
  const li = rad(titelLank(t.typ, t.tmdb_id) ?? "#", tumme(bild(t.affisch, "w185")), t.titel, under);
  // Långtryck öppnar snabbmenyn, som på affischerna; betyget hämtas när den öppnas.
  const a = li.querySelector<HTMLAnchorElement>("a")!;
  Object.assign(a.dataset, {
    snabb: "", typ: t.typ, tmdb: String(t.tmdb_id), namn: t.titel,
    under: [typNamn, t.ar].filter(Boolean).join(", "),
  });
  return li;
}

function personRad(p: PersonTraff): HTMLLIElement {
  const under = [YRKE[p.yrke ?? ""] ?? "Person"];
  if (p.kand_for.length) under.push(`känd för ${p.kand_for.slice(0, 2).join(" och ")}`);
  return rad(`/m/person/${p.id}`, tumme(bild(p.bild, "w185"), true), p.namn, under);
}

function visaTraffar(lista: HTMLElement, titlar: Traff[], personer: PersonTraff[], personerForst: boolean): void {
  const titelRader = titlar.map((t) => titelRad(t));
  const personRader = personer.map((p) => personRad(p));
  lista.replaceChildren(...(personerForst ? [...personRader, ...titelRader] : [...titelRader, ...personRader]));
}

function init(): void {
  const falt = document.querySelector<HTMLInputElement>("[data-sok]");
  if (!falt || falt.dataset.init) return;
  falt.dataset.init = "1";
  const traffar = document.querySelector<HTMLElement>("[data-traffar]")!;
  const besked = document.querySelector<HTMLElement>("[data-besked]")!;
  const senasteSek = document.querySelector<HTMLElement>("[data-senaste]")!;
  const senasteLista = document.querySelector<HTMLElement>("[data-senaste-lista]")!;
  const forslagSek = document.querySelector<HTMLElement>("[data-forslag]")!;
  const forslagLista = document.querySelector<HTMLElement>("[data-forslag-lista]")!;
  let timer: number | undefined;
  let styrning: AbortController | null = null;
  let forslagHamtat = false;

  // Tomläget: senaste sökningarna och det som är populärt just nu, varannan
  // film och serie. Utforskas svar är cachat, så det här går fort.
  async function hamtaForslag(): Promise<void> {
    if (forslagHamtat) return;
    forslagHamtat = true;
    try {
      const res = await fetch("/api/proxy/mobil/utforska", { credentials: "same-origin" });
      if (!res.ok) return;
      const d = (await res.json()) as { filmer?: Traff[]; serier?: Traff[] };
      const f = d.filmer ?? [], s = d.serier ?? [];
      const blandat: Traff[] = [];
      for (let i = 0; blandat.length < MAX_FORSLAG && (i < f.length || i < s.length); i++) {
        if (f[i]) blandat.push(f[i]);
        if (s[i] && blandat.length < MAX_FORSLAG) blandat.push(s[i]);
      }
      forslagLista.replaceChildren(...blandat.map((t, i) => {
        const li = titelRad(t);
        li.querySelector("a")!.prepend(el("span", "nr", String(i + 1)));
        return li;
      }));
      visaSenaste();
    } catch {
      /* Förslagen är bara en hjälp; sökningen fungerar ändå. */
    }
  }

  function visaSenaste(): void {
    const s = senaste();
    const tomt = !falt!.value.trim();
    forslagSek.hidden = !tomt || forslagLista.childElementCount === 0;
    senasteSek.hidden = !tomt || s.length === 0;
    senasteLista.replaceChildren(...s.map((q) => {
      const li = el("li");
      const b = el("button", "", q);
      b.type = "button";
      b.onclick = () => { falt!.value = q; void sok(q, true); };
      li.append(b);
      return li;
    }));
  }

  async function sok(q: string, spara: boolean): Promise<void> {
    q = q.trim();
    visaSenaste();
    styrning?.abort();
    if (q.length < 2) {
      traffar.replaceChildren();
      besked.textContent = "";
      return;
    }
    styrning = new AbortController();
    try {
      const res = await fetch(`/api/proxy/mobil/sok?q=${encodeURIComponent(q)}`, { signal: styrning.signal, credentials: "same-origin" });
      if (!res.ok) throw new Error(String(res.status));
      const d = (await res.json()) as { titlar: Traff[]; personer: PersonTraff[]; personer_forst?: boolean };
      visaTraffar(traffar, d.titlar, d.personer, !!d.personer_forst);
      besked.textContent = d.titlar.length + d.personer.length ? "" : `Inget hittades för "${q}". Prova originaltiteln.`;
      if (spara) sparaSenaste(q);
    } catch (e) {
      if ((e as Error).name === "AbortError") return;
      besked.textContent = "Sökningen gick inte att göra. Kontrollera anslutningen och försök igen.";
    }
  }

  falt.addEventListener("input", () => {
    clearTimeout(timer);
    timer = window.setTimeout(() => void sok(falt.value, false), 250);
  });
  falt.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      clearTimeout(timer);
      void sok(falt.value, true);
      falt.blur();
    }
  });
  // En träff man öppnar räknas som en sökning värd att spara.
  traffar.addEventListener("click", () => {
    const q = falt.value.trim();
    if (q.length >= 2) sparaSenaste(q);
  });
  document.querySelector("[data-rensa]")?.addEventListener("click", () => {
    localStorage.removeItem(NYCKEL);
    visaSenaste();
  });
  document.querySelector<HTMLAnchorElement>("[data-avbryt]")?.addEventListener("click", (e) => {
    if (history.length > 1) {
      e.preventDefault();
      history.back();
    }
  });
  visaSenaste();
  void hamtaForslag();
  falt.focus();
}

document.addEventListener("astro:page-load", init);
