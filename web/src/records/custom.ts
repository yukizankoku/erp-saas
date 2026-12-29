/** Field kustom `cf.*`: baris & isian form ↔ objek `custom_fields` di API (ADR 0014 §4–§5). */
import type { FieldMeta, ModelMeta, Row } from "./meta";

export const CUSTOM_PREFIX = "cf.";

/** Nilai field kustom bertipe `money`. */
export interface Money {
  amount: string;
  currency: string;
}
export const asMoney = (v: unknown): Money | null => (typeof v === "object" && v !== null && "amount" in v ? (v as Money) : null);

/** `1500000.5000` → `1500000.5`: nol di belakang berasal dari presisi kolom, bukan isian pengguna. */
const trimZeros = (v: unknown) => (typeof v === "string" && /^-?\d+\.\d+$/.test(v) ? v.replace(/\.?0+$/, "") : v);

/**
 * Baris API → baris tampilan. `custom_fields: {k}` → `cf.k` untuk semua field di metadata; yang tak terisi
 * eksplisit `undefined` agar `rebase` melihatnya. Desimal kolom dirapikan.
 */
export function flattenCustom(source: Row, meta: ModelMeta): Row {
  const decimals = meta.fields.filter((f) => !f.custom && (f.type === "number" || f.type === "money"));
  const row = decimals.length ? { ...source, ...Object.fromEntries(decimals.map((f) => [f.key, trimZeros(source[f.key])])) } : source;
  const values = (row.custom_fields ?? {}) as Row;
  const own = meta.fields.filter((f) => f.custom).map((f) => [f.key, values[f.key.slice(CUSTOM_PREFIX.length)]]);
  return own.length ? { ...row, ...Object.fromEntries(own) } : row;
}

/** Kebalikannya, untuk body POST/PATCH. */
export function nestCustom(body: Row): Row {
  const plain = Object.entries(body).filter(([k]) => !k.startsWith(CUSTOM_PREFIX));
  const custom = Object.entries(body).filter(([k]) => k.startsWith(CUSTOM_PREFIX));
  if (!custom.length) return body;
  return { ...Object.fromEntries(plain), custom_fields: Object.fromEntries(custom.map(([k, v]) => [k.slice(CUSTOM_PREFIX.length), v])) };
}

/** Isian form → nilai API; `null` = kosong. Desimal & uang tetap string (tanpa float). */
export function customValue(f: FieldMeta, v: unknown): unknown {
  if (f.type === "boolean") return typeof v === "boolean" ? v : f.required ? false : null;
  if (f.type === "money") {
    const amount = String(asMoney(v)?.amount ?? "").trim();
    return amount ? { amount, currency: (f.currency ?? asMoney(v)?.currency ?? "").trim().toUpperCase() } : null;
  }
  if (Array.isArray(v)) return v.length ? [...(v as string[])].sort() : null;
  const text = typeof v === "string" ? v.trim() : v;
  if (text === undefined || text === null || text === "") return null;
  // Bilangan bulat dikirim sebagai angka JSON; di luar batas aman tetap string (server yang menolak).
  return f.type === "number" && f.scale === 0 && Number.isSafeInteger(Number(text)) ? Number(text) : text;
}

/** Terisi rujukan yang tak boleh dilihat pengguna: server mengirim `null`, bukan menghilangkan key-nya. */
export const isHiddenRef = (f: FieldMeta, v: unknown) => f.custom === true && f.type === "reference" && v === null;

/** Perubahan satu field kustom untuk dikirim, atau `undefined` bila tak perlu. `before` null = record baru. */
export function customChange(f: FieldMeta, v: unknown, before: Row | null): { value: unknown } | undefined {
  const value = customValue(f, v);
  // Record baru: `null` hanya dikirim untuk menolak nilai default.
  if (!before) return value !== null || f.defaultValue !== undefined ? { value } : undefined;
  const old = f.type === "boolean" ? (before[f.key] ?? null) : customValue(f, before[f.key]);
  return JSON.stringify(value) === JSON.stringify(old) ? undefined : { value };
}

const pad = (n: string, width: number) => n.padStart(width, "0");

/** ISO UTC → nilai `<input type="datetime-local">` menurut jam di `tz`; "" bila tak valid. */
export function toLocalInput(iso: string, tz: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).formatToParts(at);
  const p = (type: string) => parts.find((x) => x.type === type)?.value ?? "";
  return `${pad(p("year"), 4)}-${p("month")}-${p("day")}T${p("hour")}:${p("minute")}${p("second") === "00" ? "" : `:${p("second")}`}`;
}

/** Kebalikannya. Jam yang tak ada (awal waktu musim panas) digeser, bukan ditolak. */
export function fromLocalInput(local: string, tz: string): string {
  const wall = Date.parse(`${local}Z`);
  if (Number.isNaN(wall)) return "";
  const offset = (at: number) => Date.parse(`${toLocalInput(new Date(at).toISOString(), tz)}Z`) - at;
  const at = wall - offset(wall - offset(wall));
  return new Date(at).toISOString().replace(".000Z", "Z");
}
