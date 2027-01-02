/**
 * Exact decimal strings (ADR 0024 §4): reading user-typed numbers, formatting, sum and compare. Never float.
 * A canonical value is what the API speaks: `-1234.5` (dot = decimal, no grouping).
 */
import type { Locale } from "@erp/i18n";

/** Prefix that keeps unreadable input apart from canonical values: `?0.500` must not pass as 0.5. */
export const UNREADABLE = "?";

const CANONICAL = /^-?\d+(\.\d+)?$/;
const TAG = { id: "id-ID", en: "en-US" } as const;

const grouped = (text: string, separator: string) => new RegExp(`^[1-9]\\d{0,2}(\\${separator}\\d{3})+$`).test(text);

/**
 * Typed text to canonical decimal: "" when blank, `null` when unreadable. The user's language only decides
 * the ambiguous case: one separator followed by exactly three digits.
 */
export function readDecimal(input: string, locale: Locale): string | null {
  let s = input.replace(/\s/g, ""); // includes NBSP and narrow NBSP
  if (!s) return "";
  const stripCurrency = () => { s = s.replace(/^(rp\.?|idr)|(rp|idr)$/gi, ""); };
  stripCurrency();
  let negative = /^\(.*\)$/.test(s);
  if (negative) s = s.slice(1, -1);
  else {
    stripCurrency();
    negative = s.startsWith("-") || s.endsWith("-");
    if (negative) s = s.startsWith("-") ? s.slice(1) : s.slice(0, -1);
  }
  stripCurrency();
  if (!/^[\d.,]*\d$/.test(s)) return null;

  const separators = s.match(/[.,]/g) ?? [];
  const last = separators.at(-1);
  let integer = s;
  let fraction = "";
  if (last) {
    const at = s.lastIndexOf(last);
    const head = s.slice(0, at);
    const tail = s.slice(at + 1);
    if (new Set(separators).size > 1) {
      const other = last === "." ? "," : ".";
      if (!grouped(head, other)) return null;
      [integer, fraction] = [head.replaceAll(other, ""), tail];
    } else if (separators.length > 1) {
      if (!grouped(s, last)) return null;
      integer = s.replaceAll(last, "");
    } else if (tail.length === 3 && last === (locale === "id" ? "." : ",")) {
      if (!grouped(s, last)) return null;
      integer = head + tail;
    } else [integer, fraction] = [head, tail];
  }
  integer = integer.replace(/^0+(?=\d)/, "") || "0";
  const out = fraction ? `${integer}.${fraction}` : integer;
  return negative && /[1-9]/.test(out) ? `-${out}` : out;
}

/** Canonical value as editable text: no grouping, so typing more digits cannot change its meaning. */
export const editableDecimal = (value: string, locale: Locale): string =>
  CANONICAL.test(value) && locale === "id" ? value.replace(".", ",") : value;

/** Locale display with grouping, without going through float. */
export function formatDecimal(value: string, locale: Locale): string {
  if (!CANONICAL.test(value)) return value;
  const negative = value.startsWith("-");
  const [int = "0", fraction] = (negative ? value.slice(1) : value).split(".");
  const separator = locale === "id" ? "," : ".";
  return `${negative ? "-" : ""}${new Intl.NumberFormat(TAG[locale]).format(BigInt(int))}${fraction ? separator + fraction : ""}`;
}

/** Scales canonical values to one common number of fraction digits. */
function scaled(values: string[]): { scale: number; units: bigint[] } {
  const parts = values.map((v) => v.split("."));
  const scale = Math.max(0, ...parts.map(([, f = ""]) => f.length));
  return { scale, units: parts.map(([i = "0", f = ""]) => BigInt(i + f.padEnd(scale, "0"))) };
}

/** Compare two canonical decimals (-1, 0, 1). */
export function compareDecimal(a: string, b: string): number {
  const [x = 0n, y = 0n] = scaled([a, b]).units;
  return x === y ? 0 : x > y ? 1 : -1;
}

/** Exact sum of canonical decimals. */
export function sumDecimals(values: string[]): string {
  const { scale, units } = scaled(values);
  const total = units.reduce((sum, n) => sum + n, 0n);
  const digits = String(total < 0n ? -total : total).padStart(scale + 1, "0");
  const out = scale ? `${digits.slice(0, -scale)}.${digits.slice(-scale)}` : digits;
  return total < 0n ? `-${out}` : out;
}
