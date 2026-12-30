/**
 * Draf isian form yang belum disimpan (CORE-UX-03, ADR 0019 §5): hanya di tab ini (`sessionStorage`) dan hanya
 * isian yang diubah pengguna, bukan salinan record. Dibuang saat tersimpan, dibatalkan, atau logout.
 */
import type { Row } from "./meta";

const PREFIX = "erp.draft.";

export interface Draft {
  /** Versi record saat isian terakhir diubah; berbeda = datanya sudah berubah sejak itu. */
  version?: unknown;
  values: Row;
}

export const draftKey = (o: { userId: string; tenantId: string; companyId: string; model: string; id?: string }) =>
  PREFIX + [o.userId, o.tenantId, o.companyId, o.model, o.id ?? "new"].join(":");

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

/** Buang semua draf, kecuali milik `userId`: sesi yang berakhir lalu masuk lagi tidak menghilangkan isian. */
export function clearDrafts(userId?: string): void {
  try {
    const keep = userId && `${PREFIX}${userId}:`;
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(PREFIX) && !(keep && key.startsWith(keep))) sessionStorage.removeItem(key);
  } catch {
    /* penyimpanan diblokir */
  }
}
