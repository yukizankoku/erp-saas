/** Company aktif per tenant: hanya ID (bukan rahasia), per-browser; aman bila storage tak tersedia. */
const PREFIX = "erp.activeCompany.";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function readActiveCompany(tenantId: string | null): string | null {
  if (!tenantId) return null;
  try {
    const v = localStorage.getItem(PREFIX + tenantId);
    return v && UUID.test(v) ? v : null;
  } catch {
    return null;
  }
}

export function writeActiveCompany(tenantId: string | null, companyId: string | null): void {
  if (!tenantId) return;
  try {
    if (companyId) localStorage.setItem(PREFIX + tenantId, companyId);
    else localStorage.removeItem(PREFIX + tenantId);
  } catch {
    /* storage diblokir: abaikan */
  }
}

/** Company aktif untuk header `X-Company-Id` (dibaca klien API saat tiap request; diisi `CompanyProvider`). */
let current: string | null = null;
export const getCurrentCompanyId = (): string | null => current;
export const setCurrentCompanyId = (id: string | null): void => {
  current = id;
};

/**
 * Endpoint yang tidak boleh membawa header: origin lain, auth, daftar company itu sendiri (pilihan
 * basi tak boleh menggagalkannya), dan log audit.
 */
export function shouldSendCompanyHeader(url: string, origin: string = window.location.origin): boolean {
  let u: URL;
  try {
    u = new URL(url, origin);
  } catch {
    return false;
  }
  if (u.origin !== new URL(origin).origin) return false;
  const p = u.pathname;
  // Audit: entri tanpa company (mis. role, anggota, data perusahaan) atau milik company lain yang
  // boleh diakses akan tersaring bila header dikirim; server tetap membatasi menurut scope user.
  return !p.startsWith("/api/v1/auth/") && !p.startsWith("/api/v1/audit/") && p !== "/api/v1/org/companies" && p !== "/api/v1/org/companies/choices";
}
