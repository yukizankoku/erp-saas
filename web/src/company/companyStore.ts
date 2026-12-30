/** Company aktif per tenant: hanya ID (bukan rahasia), per-browser; aman bila storage tak tersedia. */
const PREFIX = "erp.activeCompany.";
const LINK_PARAM = "company";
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

/** Company yang diminta tautan (`?company=`), mis. dari notifikasi (#361). */
export function linkedCompany(search: string): string | null {
  const v = new URLSearchParams(search).get(LINK_PARAM);
  return v && UUID.test(v) ? v.toLowerCase() : null;
}

/** Query string tanpa `?company=`: hanya berlaku sekali, saat tautannya dibuka. */
export function withoutLinkedCompany(search: string): string {
  const params = new URLSearchParams(search);
  params.delete(LINK_PARAM);
  const rest = params.toString();
  return rest && `?${rest}`;
}

/** Company aktif untuk header `X-Company-Id` (dibaca klien API saat tiap request; diisi `CompanyProvider`). */
let current: string | null = null;
export const getCurrentCompanyId = (): string | null => current;
export const setCurrentCompanyId = (id: string | null): void => {
  current = id;
};

const NO_COMPANY = ["/api/v1/auth/", "/api/v1/audit/", "/api/v1/approval/inbox", "/api/v1/approval/requests"];

/**
 * Endpoint yang tidak boleh membawa header: origin lain, auth, daftar company itu sendiri (pilihan
 * basi tak boleh menggagalkannya), log audit, dan kotak masuk persetujuan.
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
  // Persetujuan (#358): pengajuan di perusahaan lain dalam scope user ikut tampil dan bisa diputuskan.
  return !NO_COMPANY.some((prefix) => p.startsWith(prefix)) && p !== "/api/v1/org/companies" && p !== "/api/v1/org/companies/choices";
}
