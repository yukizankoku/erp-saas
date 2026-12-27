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

const BYTE_UNITS = ["byte", "kilobyte", "megabyte", "gigabyte", "terabyte"] as const;

/** Ukuran berkas basis 1024 (selaras katalog paket MiB/GiB), maksimal satu desimal. */
export function formatBytes(bytes: number, locale: Locale): string {
  let value = bytes;
  let i = 0;
  while (Math.round(value * 10) / 10 >= 1024 && i < BYTE_UNITS.length - 1) {
    value /= 1024;
    i += 1;
  }
  return formatNumber(value, locale, { style: "unit", unit: BYTE_UNITS[i], maximumFractionDigits: 1 });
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

/** Instan UTC awal hari `date` (YYYY-MM-DD) + `addDays` pada zona waktu tertentu (aman DST). */
export function startOfDay(date: string, timeZone: string, addDays = 0): Date {
  const [y = 0, m = 1, d = 1] = date.split("-").map(Number);
  const wall = Date.UTC(y, m - 1, d + addDays);
  const offset = (at: number): number => {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric",
    }).formatToParts(new Date(at));
    const get = (type: string) => Number(parts.find((p) => p.type === type)?.value);
    return Date.UTC(get("year"), get("month") - 1, get("day"), get("hour"), get("minute"), get("second")) - at;
  };
  // Dua langkah: offset pada tebakan pertama bisa berbeda dari offset pada hasilnya (pergantian DST).
  // Bila jam 00:00 dilompati DST (mis. Santiago), hasilnya jatuh ke hari sebelumnya → ambil saat pergantiannya.
  const at = wall - offset(wall - offset(wall));
  return new Date(Math.max(at, wall - offset(at)));
}
