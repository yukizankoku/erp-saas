import { ApiError } from "@erp/api-client";

/** Petakan 422 ke pesan per field (hanya field yang dikenal); sisanya kosong. */
export function fieldErrorMap<K extends string>(e: unknown, keys: readonly K[], message: string): Partial<Record<K, string>> {
  const out: Partial<Record<K, string>> = {};
  if (e instanceof ApiError && e.status === 422) {
    for (const fe of e.fieldErrors) {
      const k = fe.loc[fe.loc.length - 1] as K;
      if (keys.includes(k)) out[k] = message;
    }
  }
  return out;
}
