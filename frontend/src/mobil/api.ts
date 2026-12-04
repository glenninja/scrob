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

export async function hamtaHem(token: string): Promise<Hem> {
  const res = await fetch(`${BAS}/mobil/hem`, { headers: { Authorization: `Bearer ${token}` } });
  if (!res.ok) throw new Error(`mobil/hem ${res.status}`);
  return res.json();
}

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

/** Länk till titeln. Titelsidan byggs i fas 2; till dess öppnas gamla Scrob. */
export function titelLank(typ: "film" | "serie", tmdbId: number | null, tvdbId?: number | null): string | null {
  if (typ === "film") return tmdbId ? `/media/movie/${tmdbId}` : null;
  if (tmdbId) return `/show/${tmdbId}`;
  return tvdbId ? `/show/tvdb/${tvdbId}` : null;
}
