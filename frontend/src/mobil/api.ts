// Scrob Mobil – anrop från servern (SSR) till backend. Fork-egen fil.
// Klienten anropar i stället /api/proxy/... (se hem/klient.ts).

const BACKEND_PORT = (import.meta.env.BACKEND_PORT as string | undefined) ?? "7331";
const BAS = `http://localhost:${BACKEND_PORT}`;

export interface NyssSett {
  nyckel: string;
  typ: "film" | "sasong";
  titel: string;
  ar: number | null;
  sasong: number | null;
  antal_avsnitt: number | null;
  affisch: string | null;
  bakgrund: string | null;
  sett: string;
  betyg_for: Record<string, string | number | null>;
}

export type Leverans = "jellyfin" | "laddas" | "saknas";

/** En rad i Fortsätt: en serie med nästa avsnitt, eller en påbörjad film. */
export interface Fortsatt {
  typ: "serie" | "film";
  tmdb_id: number | null;
  titel: string;
  affisch: string | null;
  bakgrund: string | null;
  senast: string | null;
  ny?: boolean;
  status?: Leverans;
  /** Hur mycket som laddats ner (0–100) när status är "laddas". */
  ladd_procent?: number | null;
  // serie
  show_id?: number;
  show_tmdb_id?: number | null;
  avsnitt_titel?: string | null;
  sasong?: number | null;
  avsnitt?: number | null;
  antal_i_sasong?: number | null;
  avsnitt_kvar?: number | null;
  bild?: string | null;
  // film
  procent?: number;
  kvar_min?: number | null;
}

/** Redo att se: det i Att se som finns i Jellyfin. */
export interface Redo {
  list_item_id: number;
  media_id: number;
  typ: "film" | "serie";
  tmdb_id: number | null;
  tvdb_id: number | null;
  titel: string;
  ar: number | null;
  affisch: string | null;
  ny: boolean;
}

/** Nytt sen sist: släppt av det som bevakas i Sonarr och Radarr. */
export interface Nytt {
  typ: "film" | "serie";
  tmdb_id: number | null;
  tvdb_id: number | null;
  titel: string;
  affisch: string | null;
  text: string;
  status: Leverans;
  /** Hur mycket som laddats ner (0–100) när status är "laddas". */
  procent?: number | null;
  ny: boolean;
  datum: string | null;
}

export interface Kommer {
  tmdb_id: number | null;
  tvdb_id: number | null;
  titel: string;
  affisch: string | null;
  datum: string;
  sasong: number | null;
  avsnitt: number | null;
  premiar: boolean;
  antal: number;
}

export type HemDel = "nytt" | "fortsatt" | "redo" | "kommer";

export interface Hem {
  nyss_sett: NyssSett[];
  nytt: Nytt[];
  fortsatt: Fortsatt[];
  redo: Redo[];
  kommer: Kommer[];
  ordning: HemDel[];
  sen_sist: string | null;
  kallor: { sonarr: boolean; radarr: boolean };
}

export type Typ = "film" | "serie";
export type Status = "jellyfin" | "begard" | "hamtas" | null;

export interface Externa {
  imdb: number | null;
  rt: number | null;
  rt_publik: number | null;
}

/** Ett kort i Utforska, sök och på personsidor. */
export interface Kort {
  typ: Typ;
  tmdb_id: number;
  titel: string;
  ar: number | null;
  datum: string | null;
  affisch: string | null;
  bakgrund: string | null;
  oversikt?: string;
  varfor?: string;
  status: Status;
  /** Hur mycket som laddats ner (0–100) när status är "hamtas". */
  procent?: number | null;
  att_se: boolean;
  sett: boolean;
  mitt_betyg: number | null;
  betyg: Externa | null;
  genrer?: number[];
  /** Bara i Utvalt: titelns logotyp, en affisch utan text och YouTube-nyckeln till trailern. */
  logo?: string | null;
  affisch_textlos?: string | null;
  trailer?: string | null;
  /** Trailern finns som fil på servern (spelas utan YouTube): /mobil/trailerfil/{trailer}.mp4. */
  trailer_fil?: boolean;
  /** Mätt på servern: var trailern börjar (s) och bildytan innanför svarta kanter [x, y, b, h, B, H]. */
  trailer_start?: number;
  trailer_crop?: number[];
  /** Bara i För dig: "Liknar Oppenheimer", längd eller antal säsonger, genrer, fakta och teman. */
  liknar?: string | null;
  omfang?: string | null;
  genrer_text?: string[];
  fakta?: string[];
  teman?: string[];
}

export interface Mer {
  trailer: { youtube: string; namn: string; klar?: boolean; hamtas?: boolean; start?: number | null } | null;
  liknande: Kort[];
  regissor: { namn: string; id: number; kort: Kort[] } | null;
}

export interface Utforska {
  utvalda: Kort[];
  for_dig: Kort[];
  filmer: Kort[];
  serier: Kort[];
  snart_bio?: Kort[];
  nya_serier?: Kort[];
  har_froer: boolean;
  /** Hur många förslag veckans hög i För dig hade från början. */
  hog_totalt?: number;
  styrning?: Styrning;
  trailer_ljud?: boolean;
  hog_autostart?: boolean;
}

/** Attribut för långtryck (snabbmeny.ts) för ett TMDB-kort. */
export function snabbData(k: Kort): Record<string, string> {
  const d: Record<string, string> = {
    "data-snabb": "",
    "data-typ": k.typ,
    "data-tmdb": String(k.tmdb_id),
    "data-namn": k.titel,
    "data-under": [k.typ === "film" ? "Film" : "Serie", k.ar].filter(Boolean).join(", "),
    "data-att-se": k.att_se ? "1" : "0",
    "data-genrer": (k.genrer ?? []).join(","),
    "data-sett": k.sett ? "1" : "0",
    "data-har": k.status === "jellyfin" ? "1" : "0",
    "data-ej": "1",
  };
  if (k.mitt_betyg != null) d["data-betyg"] = String(k.mitt_betyg);
  return d;
}

/** Attribut för långtryck på en affisch utan fullt Kort (Fortsätt, Kommer snart,
 * kalendern, sök). Läget i Att se och betyget hämtas då när menyn öppnas. */
export function snabb(typ: Typ, tmdbId: number | null | undefined, namn: string, under: string): Record<string, string> {
  if (!tmdbId) return {};
  return { "data-snabb": "", "data-typ": typ, "data-tmdb": String(tmdbId), "data-namn": namn, "data-under": under };
}

export interface Person {
  id: number;
  namn: string;
  bild: string | null;
  yrke: string | null;
  titlar: Kort[];
}

export interface Avsnitt {
  nummer: number;
  titel: string;
  datum: string | null;
  sant: boolean;
  sett: boolean;
  langd: number | null;
}

export interface Sasong {
  nummer: number;
  namn: string | null;
  ar: number | null;
  antal: number;
  sedda: number;
  i_jellyfin: boolean;
  mitt_betyg: number | null;
  avsnitt: Avsnitt[];
}

export interface Titel {
  typ: Typ;
  tmdb_id: number;
  tvdb_id?: number | null;
  media_id: number | null;
  titel: string;
  originaltitel: string | null;
  ar: number | null;
  ar_slut?: number | null;
  pagar?: boolean;
  datum?: string | null;
  langd?: number | null;
  genrer: string[];
  oversikt: string;
  tagline: string | null;
  affisch: string | null;
  bakgrund: string | null;
  regi?: string[];
  skapad_av?: string[];
  skadespelare: string[];
  betyg: Externa | null;
  tmdb_betyg: number | null;
  mitt_betyg: number | null;
  status: Status;
  sett: boolean;
  senast_sett: string | null;
  sasonger?: Sasong[];
  att_se: { list_id: number | null; item_id: number | null };
  imdb_id: string | null;
}

export interface HyllPost {
  typ: Typ;
  tmdb_id: number | null;
  tvdb_id: number | null;
  titel: string;
  ar: number | null;
  affisch: string | null;
  senast_sett: string | null;
  tillagd: string | null;
  mitt_betyg: number | null;
  i_jellyfin: boolean;
  att_se: boolean;
  /** När titeln lades i Att se (för sorteringen där). */
  att_se_tillagd?: string | null;
  /** IMDb (0–10), kritiker och publik (procent) för det som ligger i Att se. */
  betyg?: { imdb: number | null; rt: number | null; rt_publik: number | null } | null;
}

export interface HistorikRad {
  typ: "film" | "avsnitt";
  tmdb_id: number | null;
  tvdb_id?: number | null;
  titel: string;
  affisch: string | null;
  ar?: number | null;
  tid: string;
  fran: string;
  text?: string;
  mitt_betyg?: number | null;
}

export interface Historik {
  fran: string;
  till: string;
  idag: string;
  foregaende: string;
  nasta: string | null;
  dagar: { datum: string; rader: HistorikRad[] }[];
  kalender: Record<string, string | null>;
  summa: { filmer: number; avsnitt: number };
}

export function hamtaMer(token: string, typ: Typ, id: string): Promise<Mer> {
  return hamta<Mer>(token, `/mobil/titel/${typ}/${id}/mer`);
}

async function hamta<T>(token: string, sokvag: string): Promise<T> {
  const res = await fetch(`${BAS}${sokvag}`, { headers: { Authorization: `Bearer ${token}` } });
  if (!res.ok) throw new Error(`${sokvag} ${res.status}`);
  return res.json();
}

export const hamtaHem = (token: string) => hamta<Hem>(token, "/mobil/hem");
export const hamtaUtforska = (token: string) => hamta<Utforska>(token, "/mobil/utforska");
export const hamtaPerson = (token: string, id: number) => hamta<Person>(token, `/mobil/person/${id}`);
export const hamtaHyllan = (token: string) => hamta<{ titlar: HyllPost[] }>(token, "/mobil/hyllan");
export const hamtaSett = (token: string) => hamta<{ titlar: HyllPost[] }>(token, "/mobil/historik/sett");
export const hamtaHistorik = (token: string, till?: string) =>
  hamta<Historik>(token, `/mobil/historik${till ? `?till=${encodeURIComponent(till)}` : ""}`);
export const hamtaTitel = (token: string, typ: Typ, id: number) => hamta<Titel>(token, `/mobil/titel/${typ}/${id}`);

/** Bild via backendens bildproxy (samma som tmdbImageUrl i lib/api.ts). */
export function bild(path: string | null | undefined, storlek = "w342"): string | null {
  if (!path) return null;
  if (/^https?:\/\//.test(path)) {
    const tmdb = /image\.tmdb\.org\/t\/p\/[^/]+(\/.+)$/.exec(path);
    if (tmdb) return `/api/proxy/media/image/${storlek}${tmdb[1]}`;
    const tvdb = /artworks\.thetvdb\.com(\/.+)$/.exec(path);
    if (tvdb) return `/api/proxy/media/image/tvdb${tvdb[1]}`;
    return path;
  }
  return `/api/proxy/media/image/${storlek}${path.startsWith("/") ? path : `/${path}`}`;
}

/** Länk till titelsidan. Serier som bara finns hos TheTVDB öppnas i gamla Scrob. */
export function titelLank(typ: Typ, tmdbId: number | null, tvdbId?: number | null): string | null {
  if (tmdbId) return `/m/titel/${typ}/${tmdbId}`;
  return typ === "serie" && tvdbId ? `/show/tvdb/${tvdbId}` : null;
}

/** Gamla Scrob-sidor laddas om helt; sidor i mobilappen byter vy utan omladdning. */
export const arMobil = (href: string | null | undefined) => !!href && href.startsWith("/m/");

export type Tema = "biograf" | "streaming" | "scrob";
export const TEMAN: { id: Tema; namn: string; beskrivning: string; bg: string; yta: string; accent: string }[] = [
  { id: "biograf", namn: "Biograf", beskrivning: "Varm svart, bärnsten och serif", bg: "#0d0c0b", yta: "#201d1a", accent: "#f5b74a" },
  { id: "streaming", namn: "Streaming", beskrivning: "Blåsvart med glas, vitt och SF", bg: "#080b12", yta: "#1c2230", accent: "#ffffff" },
  { id: "scrob", namn: "Scrob", beskrivning: "Neutral svart, lila och Inter", bg: "#09090b", yta: "#232327", accent: "#c084fc" },
];
export function arTema(v: unknown): v is Tema {
  return v === "biograf" || v === "streaming" || v === "scrob";
}
export type KallaId = "imdb" | "rt" | "publik";
export const KALLOR: { id: KallaId; namn: string; beskrivning: string }[] = [
  { id: "imdb", namn: "IMDb", beskrivning: "Betyg 1–10 från IMDb" },
  { id: "rt", namn: "Kritiker", beskrivning: "Rotten Tomatoes, andel positiva recensioner" },
  { id: "publik", namn: "Publik", beskrivning: "Rotten Tomatoes, andel nöjda tittare" },
];
/** Kakan mobil_kallor: "imdb,rt", eller "-" för inga. Saknas den visas alla. */
export function lasKallor(kaka: string | undefined | null): KallaId[] {
  if (kaka == null || kaka === "") return KALLOR.map((k) => k.id);
  const valda = kaka.split(",");
  return KALLOR.map((k) => k.id).filter((id) => valda.includes(id));
}
export function kallorKaka(valda: KallaId[]): string {
  return valda.length ? valda.join(",") : "-";
}
export type Styrning = "bada" | "svep" | "knappar";
export interface ForDigVal {
  gillar: string[];
  undvik: string[];
  fran_ar: number | null;
  typ: "bada" | "film" | "serie";
  utvalt_takt: "dag" | "vecka";
}
export interface Installningar {
  tema: Tema;
  kallor?: KallaId[];
  fordig?: ForDigVal;
  styrning?: Styrning;
  trailer_ljud?: boolean;
  hog_autostart?: boolean;
  genrer?: { id: string; namn: string }[];
}
export function hamtaInstallningar(token: string): Promise<Installningar> {
  return hamta(token, "/mobil/installningar");
}

// ── Begäran till Radarr/Sonarr (B1–B3) ──────────────────────────────────────
export type BegaranSteg = "ingen" | "begard" | "vantar" | "hamtas" | "klar";
export interface BegaranStatus { steg: BegaranSteg; procent?: number | null; kvar?: string | null }
export type SasongsVal = "alla" | "kommande" | "valda";
export interface BegaranPanel {
  konfigurerad: boolean;
  tjanst: "Radarr" | "Sonarr";
  finns?: boolean;
  status?: BegaranStatus;
  profiler?: { id: number; namn: string }[];
  rotmappar?: { sokvag: string; ledigt_gb: number | null }[];
  forval?: { profil: number | null; rotmapp: string | null; sasonger: SasongsVal };
  sasonger?: { nummer: number; bevakad: boolean; filer: number; avsnitt: number }[];
}
