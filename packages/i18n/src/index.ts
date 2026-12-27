import id from "./locales/id.json";

export const SUPPORTED_LOCALES = ["id", "en"] as const;
export type Locale = (typeof SUPPORTED_LOCALES)[number];
export const DEFAULT_LOCALE: Locale = "id";

export type MessageKey = keyof typeof id;
export type Catalog = Record<string, string>;
export type Params = Record<string, string | number>;

/** Katalog yang sudah dimuat. `id` (default & fallback) selalu ada; bahasa lain dimuat lazy lewat
 * `loadLocale` agar tidak ikut JS awal (PRD §10.1). Chunk-nya tetap di-precache PWA (bisa offline). */
export const catalogs: { id: Catalog } & Partial<Record<Locale, Catalog>> = { id };

const loaders: Record<Exclude<Locale, "id">, () => Promise<{ default: Catalog }>> = {
  en: () => import("./locales/en.json"),
};

export function isLocaleLoaded(locale: Locale): boolean {
  return catalogs[locale] !== undefined;
}

/** Muat katalog bahasa (idempoten). Sebelum selesai, `t` memakai fallback `id`. */
export async function loadLocale(locale: Locale): Promise<void> {
  if (locale === "id" || isLocaleLoaded(locale)) return;
  const mod = await loaders[locale]();
  catalogs[locale] = mod.default;
}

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
  const msg = catalogs[locale]?.[key] ?? catalogs.id[key] ?? key;
  if (!params) return msg;
  return msg.replace(/\{(\w+)\}/g, (m, name: string) =>
    name in params ? String(params[name]) : m,
  );
}

export * from "./currency";
export * from "./format";
