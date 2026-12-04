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

export interface Fortsatt {
  show_id: number;
  show_tmdb_id: number | null;
  titel: string;
  avsnitt_titel: string | null;
  sasong: number | null;
  avsnitt: number | null;
  antal_i_sasong: number | null;
  avsnitt_kvar: number | null;
  affisch: string | null;
  bild: string | null;
}

export interface AttSe {
  list_item_id: number;
  media_id: number;
  typ: "film" | "serie";
  tmdb_id: number | null;
  tvdb_id: number | null;
  titel: string;
  ar: number | null;
  affisch: string | null;
}

export interface Hem {
  nyss_sett: NyssSett[];
  fortsatt: Fortsatt[];
  att_se: { list_id: number | null; poster: AttSe[] };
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
  att_se: boolean;
  sett: boolean;
  mitt_betyg: number | null;
  betyg: Externa | null;
}

export interface Utforska {
  utvalda: Kort[];
  for_dig: Kort[];
  filmer: Kort[];
  serier: Kort[];
  har_froer: boolean;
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
  manad: string;
  foregaende: string;
  nasta: string | null;
  dagar: { datum: string; rader: HistorikRad[] }[];
  kalender: Record<string, string | null>;
  summa: { filmer: number; avsnitt: number };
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
export const hamtaHistorik = (token: string, manad?: string) =>
  hamta<Historik>(token, `/mobil/historik${manad ? `?manad=${encodeURIComponent(manad)}` : ""}`);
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
