import en from "./locales/en.json";
import id from "./locales/id.json";

export const SUPPORTED_LOCALES = ["id", "en"] as const;
export type Locale = (typeof SUPPORTED_LOCALES)[number];
export const DEFAULT_LOCALE: Locale = "id";

export type MessageKey = keyof typeof id;
export type Catalog = Record<string, string>;
export type Params = Record<string, string | number>;

export const catalogs: Record<Locale, Catalog> = { id, en };

export function isLocale(value: unknown): value is Locale {
  return typeof value === "string" && (SUPPORTED_LOCALES as readonly string[]).includes(value);
}

/** Preferensi user → default company → `id`. Nilai tak dikenal dilewati. */
export function resolveLocale(userPref?: string | null, companyDefault?: string | null): Locale {
  for (const c of [userPref, companyDefault]) {
    if (isLocale(c)) return c;
  }
  return DEFAULT_LOCALE;
}

/** Terjemahkan kunci; fallback ke `id`, lalu ke kunci itu sendiri. Placeholder: `{nama}`. */
export function t(key: MessageKey | (string & {}), params?: Params, locale: Locale = DEFAULT_LOCALE): string {
  const msg = catalogs[locale][key] ?? catalogs[DEFAULT_LOCALE][key] ?? key;
  if (!params) return msg;
  return msg.replace(/\{(\w+)\}/g, (m, name: string) =>
    name in params ? String(params[name]) : m,
  );
}

export * from "./currency";
export * from "./format";
