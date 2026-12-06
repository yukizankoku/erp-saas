/** Tenant terakhir yang dipakai: hanya ID (bukan token/rahasia), per-browser; selalu aman bila storage tak tersedia. */
const KEY = "erp.lastTenantId";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function readLastTenant(): string | null {
  try {
    const v = localStorage.getItem(KEY);
    return v && UUID.test(v) ? v : null;
  } catch {
    return null;
  }
}

export function writeLastTenant(id: string): void {
  try {
    localStorage.setItem(KEY, id);
  } catch {
    /* storage diblokir: abaikan */
  }
}

/** Klaim `tid` dari access token — hanya untuk tampilan/pemilihan; server tetap memverifikasi token. */
export function tenantIdFromToken(token: string): string | null {
  try {
    const part = token.split(".")[1];
    if (!part) return null;
    const json = atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="));
    const tid = (JSON.parse(json) as { tid?: unknown }).tid;
    return typeof tid === "string" ? tid : null;
  } catch {
    return null;
  }
}
