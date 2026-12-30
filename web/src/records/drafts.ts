/**
 * Draf isian form yang belum disimpan (CORE-UX-03, ADR 0019 §5): hanya di tab ini (`sessionStorage`) dan hanya
 * isian yang diubah pengguna, bukan salinan record. Dibuang saat tersimpan, dibatalkan, atau logout.
 */
import type { FieldMeta, Row } from "./meta";

const PREFIX = "erp.draft.";

export interface Draft {
  /** Versi record saat isian mulai diubah; berbeda = datanya sudah berubah sejak itu. */
  version?: unknown;
  values: Row;
  /** Field yang ikut diubah tetapi isinya sengaja tidak disimpan. */
  omitted?: string[];
}

export const draftKey = (o: { userId: string; tenantId: string; companyId: string; model: string; id?: string }) =>
  PREFIX + [o.userId, o.tenantId, o.companyId, o.model, o.id ?? "new"].join(":");

/** Data pribadi dan kolom yang disembunyikan dari ekspor (mis. NPWP) tidak ditulis ke penyimpanan browser. */
export const draftable = (f: FieldMeta) => f.exportable !== false && !f.personal;

/** Nilai draf masih cocok dengan field-nya: pilihan dan jenis field kustom bisa berubah sejak disimpan. */
export function fits(f: FieldMeta, v: unknown): boolean {
  const known = (x: unknown) => !f.options || x === "" || f.options.some((o) => o.value === String(x));
  if (v === null) return true;
  if (f.multiple) return Array.isArray(v) && v.every((x) => typeof x === "string"); // opsi yang sudah dihapus tampil agar bisa dilepas
  if (f.type === "boolean") return typeof v === "boolean";
  if (f.type === "money" && f.custom) {
    const m = v as { amount?: unknown; currency?: unknown };
    return typeof m.amount === "string" && typeof m.currency === "string";
  }
  return (typeof v === "string" || typeof v === "number") && known(v);
}

export function readDraft(key: string): Draft | null {
  try {
    const d = JSON.parse(sessionStorage.getItem(key) ?? "null") as Draft | null;
    return d && typeof d.values === "object" && d.values !== null ? d : null;
  } catch {
    return null; // penyimpanan diblokir atau draf rusak
  }
}

export function writeDraft(key: string, draft: Draft | null): void {
  try {
    if (draft) sessionStorage.setItem(key, JSON.stringify(draft));
    else sessionStorage.removeItem(key);
  } catch {
    /* penyimpanan diblokir/penuh: abaikan */
  }
}

/** `readDraft` tanpa nilai yang tidak boleh disimpan: draf bisa lebih tua dari tanda di metadata. Penyimpanannya ikut dibersihkan. */
export function loadDraft(key: string, fields: FieldMeta[]): Draft | null {
  const d = readDraft(key);
  const secret = d ? fields.filter((f) => !draftable(f) && Object.hasOwn(d.values, f.key)).map((f) => f.key) : [];
  if (!d || secret.length === 0) return d;
  const values = Object.fromEntries(Object.entries(d.values).filter(([k]) => !secret.includes(k)));
  const omitted = [...new Set([...(Array.isArray(d.omitted) ? d.omitted : []), ...secret])];
  const clean = Object.keys(values).length > 0 ? { ...d, values, omitted } : null;
  writeDraft(key, clean);
  return clean;
}

/** Buang semua draf, kecuali milik `userId`: sesi yang berakhir lalu masuk lagi tidak menghilangkan isian. */
export function clearDrafts(userId?: string): void {
  try {
    const keep = userId && `${PREFIX}${userId}:`;
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(PREFIX) && !(keep && key.startsWith(keep))) sessionStorage.removeItem(key);
  } catch {
    /* penyimpanan diblokir */
  }
}
