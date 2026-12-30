import { tenantUserKey } from "../auth/userStorage";

/** Company aktif per pengguna per tenant: hanya ID (bukan rahasia), per-browser; aman bila storage tak tersedia. */
export const activeCompanyKey = (owner: Parameters<typeof tenantUserKey>[0]): string | null =>
  owner?.user && owner.activeTenantId ? tenantUserKey(owner, "company") : null;
const LINK_PARAM = "company";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function readActiveCompany(key: string | null): string | null {
  if (!key) return null;
  try {
    const v = localStorage.getItem(key);
    return v && UUID.test(v) ? v : null;
  } catch {
    return null;
  }
}

export function writeActiveCompany(key: string | null, companyId: string | null): void {
  if (!key) return;
  try {
    if (companyId) localStorage.setItem(key, companyId);
    else localStorage.removeItem(key);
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
