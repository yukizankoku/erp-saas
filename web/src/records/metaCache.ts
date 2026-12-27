/**
 * Cache metadata model: hanya di memori (tak pernah localStorage), per tenant + company + model.
 * Modul terpisah dan tanpa dependensi karena dipakai shell (`CompanyProvider`) untuk membuangnya.
 */
import type { ModelMeta } from "./meta";

export interface CachedMeta {
  etag: string;
  meta: ModelMeta;
}

const cache = new Map<string, CachedMeta>();
let epoch = 0;

export const metaCacheKey = (tenantId: string | null, companyId: string, modelKey: string) =>
  JSON.stringify([tenantId, companyId, modelKey]);
export const metaCacheEpoch = () => epoch;
export const readMetaCache = (key: string) => cache.get(key);
/** `since` = epoch saat request dimulai: respons yang tiba sesudah cache dibuang tidak disimpan. */
export function writeMetaCache(key: string, value: CachedMeta, since: number) {
  if (since === epoch) cache.set(key, value);
}
export function clearMetaCache() {
  epoch += 1;
  cache.clear();
}
