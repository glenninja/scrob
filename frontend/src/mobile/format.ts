// Scrob Mobile – formatting in Swedish (default) and English. Pure functions, tested in
// test/mobile-format.test.mjs. Each function that gives text takes `lang` last.
import type { Lang } from "./i18n.ts";

export const TIME_ZONE = "Europe/Stockholm";

const WEEKDAYS: Record<Lang, string[]> = {
  sv: ["söndag", "måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag"],
  en: ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
};
const MONTHS: Record<Lang, string[]> = {
  sv: ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"],
  en: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
};
const MONTHS_LONG: Record<Lang, string[]> = {
  sv: ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december"],
  en: ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
};

/** Swedish uses a decimal comma, English a decimal point. */
function point(s: string, lang: Lang): string {
  return lang === "en" ? s : s.replace(".", ",");
}

/** The backend sends naive UTC times ("2026-12-03T21:04:00"). */
export function parseUtc(iso: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
}

// Only digits from Intl: Node in the omnibus image lacks Swedish locale data
// (small-icu), so names of days and months come from our own lists (in both languages).
function parts(d: Date): { year: number; month: number; day: number; weekday: number; hour: number } {
  const f = new Intl.DateTimeFormat("en-US", {
    timeZone: TIME_ZONE, year: "numeric", month: "numeric", day: "numeric", hour: "numeric", hourCycle: "h23",
  }).formatToParts(d);
  const v = (t: string) => Number(f.find((p) => p.type === t)?.value ?? 0);
  const year = v("year"), month = v("month"), day = v("day");
  const weekday = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
  return { year, month, day, weekday, hour: v("hour") % 24 };
}

function dayNumber(d: Date): number {
  const p = parts(d);
  return Math.floor(Date.UTC(p.year, p.month - 1, p.day) / 86_400_000);
}

function capitalize(s: string): string {
  return `${s.charAt(0).toUpperCase()}${s.slice(1)}`;
}

/** "i dag", "i går", "i lördags" (within a week) or "3 dec"; "today", "yesterday", "on Saturday", "3 Dec". */
export function whenWatched(iso: string, now: Date = new Date(), lang: Lang = "sv"): string {
  const d = parseUtc(iso);
  const diff = dayNumber(now) - dayNumber(d);
  const en = lang === "en";
  if (diff <= 0) return en ? "today" : "i dag";
  if (diff === 1) return en ? "yesterday" : "i går";
  const p = parts(d);
  if (diff < 7) return en ? `on ${WEEKDAYS.en[p.weekday]}` : `i ${WEEKDAYS.sv[p.weekday]}s`;
  return `${p.day} ${MONTHS[lang][p.month - 1]}`;
}

const PARTS_OF_DAY: Record<Lang, [string, string, string, string, string]> = {
  sv: ["natt", "morgon", "förmiddag", "eftermiddag", "kväll"],
  en: ["night", "morning", "morning", "afternoon", "evening"],
};

function partOfDay(hour: number, lang: Lang): string {
  const [night, morning, forenoon, afternoon, evening] = PARTS_OF_DAY[lang];
  if (hour < 5) return night;
  if (hour < 10) return morning;
  if (hour < 12) return forenoon;
  if (hour < 17) return afternoon;
  if (hour < 23) return evening;
  return night;
}

/** "Torsdag kväll" / "Thursday evening" – the eyebrow on Home. */
export function dayAndTime(now: Date = new Date(), lang: Lang = "sv"): string {
  const { weekday, hour } = parts(now);
  return `${capitalize(WEEKDAYS[lang][weekday])} ${partOfDay(hour, lang)}`;
}

/** The subtitle on the rating card. */
export function justWatchedText(
  type: "movie" | "season", season: number | null, year: number | null, watchedAt: string, now?: Date, lang: Lang = "sv",
): string {
  const when = whenWatched(watchedAt, now, lang);
  if (lang === "en") {
    if (type === "season") return `Season ${season}, finished ${when}`;
    return year ? `Movie from ${year}, watched ${when}` : `Movie, watched ${when}`;
  }
  if (type === "season") return `Säsong ${season}, sedd klart ${when}`;
  return year ? `Film från ${year}, sedd ${when}` : `Film, sedd ${when}`;
}

/** The subtitle in Continue: "Säsong 2, avsnitt 5" (+ the episode's name if it is a real name). */
export function episodeText(season: number | null, episode: number | null, title?: string | null, lang: Lang = "sv"): string {
  const base = lang === "en"
    ? `Season ${season ?? "?"}, episode ${episode ?? "?"}`
    : `Säsong ${season ?? "?"}, avsnitt ${episode ?? "?"}`;
  const real = title && !/^(episode|avsnitt)\s*\d+$/i.test(title.trim());
  return real ? `${base}: ${title}` : base;
}

/** Progress in the season before the next episode, 0–1. */
export function progress(episode: number | null, count: number | null): number {
  if (!episode || !count || count <= 0) return 0;
  return Math.min(1, Math.max(0, (episode - 1) / count));
}

/** "6 kvar" ("6 left") in the season, counted from the next episode. */
export function remainingText(episode: number | null, count: number | null, lang: Lang = "sv"): string {
  if (!episode || !count) return "";
  const left = Math.max(0, count - episode + 1);
  if (lang === "en") return left === 1 ? "last" : `${left} left`;
  return left === 1 ? "sista" : `${left} kvar`;
}

/** Decimal number: 8.2 -> "8,2" in Swedish, "8.2" in English; 9 -> "9". */
export function decimal(v: number, digits = 1, lang: Lang = "sv"): string {
  return Number.isInteger(v) ? String(v) : point(v.toFixed(digits), lang);
}

/** 155 -> "2 h 35 min", 45 -> "45 min" (the same in both languages). */
export function runtimeText(min: number | null | undefined, _lang: Lang = "sv"): string {
  if (!min || min <= 0) return "";
  const h = Math.floor(min / 60), m = min % 60;
  if (!h) return `${m} min`;
  return m ? `${h} h ${m} min` : `${h} h`;
}

export interface RatingSource { key: "imdb" | "rt" | "audience"; name: string; value: string; label: string }

/** IMDb and RT shown on cards and the title page (U4, T2). Empty sources are skipped. */
export function ratingSources(
  b: { imdb: number | null; rt: number | null; rt_audience: number | null } | null, lang: Lang = "sv",
): RatingSource[] {
  if (!b) return [];
  const en = lang === "en";
  const pct = (v: number) => (en ? `${v}%` : `${v} %`);
  const out: RatingSource[] = [];
  if (b.imdb != null) {
    const v = point(b.imdb.toFixed(1), lang);
    out.push({ key: "imdb", name: "IMDb", value: v, label: en ? `IMDb ${v} out of 10` : `IMDb ${v} av 10` });
  }
  if (b.rt != null) {
    const v = Math.round(b.rt);
    out.push(en
      ? { key: "rt", name: "Critics", value: pct(v), label: `Rotten Tomatoes critics ${v} percent` }
      : { key: "rt", name: "Kritiker", value: pct(v), label: `Rotten Tomatoes kritiker ${v} procent` });
  }
  if (b.rt_audience != null) {
    const v = Math.round(b.rt_audience);
    out.push(en
      ? { key: "audience", name: "Audience", value: pct(v), label: `Rotten Tomatoes audience ${v} percent` }
      : { key: "audience", name: "Publik", value: pct(v), label: `Rotten Tomatoes publik ${v} procent` });
  }
  return out;
}

const STATUS: Record<Lang, Record<string, string>> = {
  sv: { jellyfin: "I Jellyfin", downloading: "Hämtas", requested: "Begärd" },
  en: { jellyfin: "In Jellyfin", downloading: "Downloading", requested: "Requested" },
};

/** The status on a poster (U5). */
export function statusText(s: string | null | undefined, lang: Lang = "sv"): string {
  return (s && Object.hasOwn(STATUS[lang], s) ? STATUS[lang][s] : "");
}

/** A date without time ("2026-12-16") as "16 dec" / "16 Dec". */
export function dateText(iso: string | null | undefined, lang: Lang = "sv"): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso ?? "");
  return m ? `${Number(m[3])} ${MONTHS[lang][Number(m[2]) - 1]}` : "";
}

/** "2026-11" -> "November 2026" (or just "November" this year). */
export function monthHeading(month: string, now: Date = new Date(), lang: Lang = "sv"): string {
  const [year, m] = month.split("-").map(Number);
  const name = MONTHS_LONG[lang][m - 1] ?? "";
  const thisYear = parts(now).year === year;
  return `${capitalize(name)}${thisYear ? "" : ` ${year}`}`;
}

/** Day heading in History: "I dag", "I går", "Lördag 22 nov"; "Today", "Yesterday", "Saturday 22 Nov". */
export function dayHeading(date: string, now: Date = new Date(), lang: Lang = "sv"): string {
  const [year, month, day] = date.split("-").map(Number);
  const utc = Date.UTC(year, month - 1, day);
  const diff = dayNumber(now) - Math.floor(utc / 86_400_000);
  const en = lang === "en";
  if (diff === 0) return en ? "Today" : "I dag";
  if (diff === 1) return en ? "Yesterday" : "I går";
  const weekday = WEEKDAYS[lang][new Date(utc).getUTCDay()];
  return `${capitalize(weekday)} ${day} ${MONTHS[lang][month - 1]}`;
}

/** The calendar's cells from `from` (a Monday) to the Sunday in the week of `until`. Days after `until` become null. */
export function calendarCells(from: string, until: string): (string | null)[] {
  const out: (string | null)[] = [];
  const d = new Date(`${from}T12:00:00Z`);
  const end = new Date(`${until}T12:00:00Z`);
  const sunday = new Date(end);
  sunday.setUTCDate(end.getUTCDate() + ((7 - end.getUTCDay()) % 7));
  for (; d <= sunday; d.setUTCDate(d.getUTCDate() + 1)) {
    const iso = d.toISOString().slice(0, 10);
    out.push(iso <= until ? iso : null);
  }
  return out;
}

/** "2026-11-02", "2026-12-06" -> "2 nov – 6 dec" (with the year unless it is this year). */
export function periodHeading(from: string, until: string, now: Date = new Date(), lang: Lang = "sv"): string {
  const thisYear = String(parts(now).year);
  const part = (iso: string) => `${dateText(iso, lang)}${iso.slice(0, 4) === thisYear ? "" : ` ${iso.slice(0, 4)}`}`;
  return `${part(from)} – ${part(until)}`;
}
