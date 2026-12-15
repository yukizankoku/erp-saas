import { currencyDecimals } from "./currency";
import type { Locale } from "./index";

const TAG: Record<Locale, string> = { id: "id-ID", en: "en-US" };

export function formatNumber(value: number, locale: Locale, opts?: Intl.NumberFormatOptions): string {
  return new Intl.NumberFormat(TAG[locale], opts).format(value);
}

export function formatCurrency(value: number, currency: string, locale: Locale): string {
  const d = currencyDecimals(currency);
  return new Intl.NumberFormat(TAG[locale], {
    style: "currency",
    currency,
    minimumFractionDigits: d,
    maximumFractionDigits: d,
  }).format(value);
}

/** Tampilkan instan UTC pada zona waktu user (IANA). */
export function formatDateTime(
  utc: Date | string,
  timeZone: string,
  locale: Locale,
  opts: Intl.DateTimeFormatOptions = { dateStyle: "medium", timeStyle: "short" },
): string {
  return new Intl.DateTimeFormat(TAG[locale], { ...opts, timeZone }).format(new Date(utc));
}

/** Tanggal bisnis (YYYY-MM-DD) dari instan UTC pada zona waktu tertentu. */
export function businessDate(utc: Date | string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(utc));
}
