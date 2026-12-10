// Scrob Mobile – the app's language: Swedish (default) or English. Fork-owned file.
//
// The texts live in i18n/<area>.ts, one file per area, each with a Swedish and an
// English dictionary with the same keys. Keys start with the area's name
// ("home.continue.heading"). A text is a string with {name} placeholders, or a
// function for texts that need plural forms or other logic.
//
// Server (Astro):  const t = tFor(langOf(Astro.cookies));  t("home.continue.heading")
// Client (script): import { t } from "../i18n";            t("home.continue.heading")
// The client reads the language from <html lang>, which MobileLayout sets.
//
// The choice is stored in preferences["mobile"]["language"] (the backend uses it for
// its own texts and push notifications); the cookie mobile_lang is a copy so that the
// page is drawn in the right language at once, like the theme.

import { common } from "./i18n/common.ts";
import { explore } from "./i18n/explore.ts";
import { home } from "./i18n/home.ts";
import { settings } from "./i18n/settings.ts";
import { shelf } from "./i18n/shelf.ts";
import { title } from "./i18n/title.ts";

export type Lang = "sv" | "en";
export const LANGS: readonly Lang[] = ["sv", "en"];
export const DEFAULT_LANG: Lang = "sv";
export const LANG_COOKIE = "mobile_lang";

const AREAS = [common, home, shelf, explore, title, settings];

export const TEXTS = {
  sv: Object.assign({}, ...AREAS.map((a) => a.sv)) as Record<string, Text>,
  en: Object.assign({}, ...AREAS.map((a) => a.en)) as Record<string, Text>,
};

export type Params = Record<string, string | number | null | undefined>;
export type Text = string | ((p: Params) => string);

/** One area's texts. The English dictionary must have exactly the Swedish keys. */
export function defineTexts<T extends Record<string, Text>>(sv: T, en: { [K in keyof T]: Text }): { sv: T; en: { [K in keyof T]: Text } } {
  return { sv, en };
}

export function isLang(v: unknown): v is Lang {
  return v === "sv" || v === "en";
}

/** The language from the cookie, on the server. */
export function langOf(cookies: { get(name: string): { value: string } | undefined }): Lang {
  const v = cookies.get(LANG_COOKIE)?.value;
  return isLang(v) ? v : DEFAULT_LANG;
}

/** The page's language, in the browser. */
export function currentLang(): Lang {
  const v = typeof document !== "undefined" ? document.documentElement.lang : "";
  return isLang(v) ? v : DEFAULT_LANG;
}

/** The text for `key` in `lang`. A missing key gives the Swedish text, then the key itself. */
export function translate(lang: Lang, key: string, params: Params = {}): string {
  const text = TEXTS[lang][key] ?? TEXTS.sv[key];
  if (text === undefined) return key;
  if (typeof text === "function") return text(params);
  return text.replace(/\{(\w+)\}/g, (m, name: string) => (params[name] ?? m) as string);
}

/** A translate function bound to one language (for Astro components). */
export function tFor(lang: Lang): (key: string, params?: Params) => string {
  return (key, params) => translate(lang, key, params);
}

/** Translate in the browser, in the page's language. */
export function t(key: string, params?: Params): string {
  return translate(currentLang(), key, params);
}
