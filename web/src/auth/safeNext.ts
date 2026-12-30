import { INVITE_PATH } from "./inviteToken";
import { SIGNUP_PATH } from "./signupToken";

/** Halaman auth publik (tanpa shell). */
export const AUTH_PATHS = ["/login", "/mfa", "/forgot-password", "/reset-password", INVITE_PATH, SIGNUP_PATH] as const;
export const isAuthPath = (path: string): boolean => (AUTH_PATHS as readonly string[]).includes(path);

/**
 * Penjaga open-redirect: hanya path same-origin yang diterima (diawali satu "/", bukan "//" atau
 * "/\\", tanpa karakter kontrol). Selain itu, atau halaman auth sendiri (cegah loop), → `fallback`.
 * Halaman undangan boleh menjadi tujuan (penerima yang sudah punya akun masuk dulu, lalu kembali ke sana),
 * tetapi tanpa hash: `next` tidak boleh menyelipkan token undangan lain.
 */
export function safeNext(raw: string | null | undefined, fallback = "/"): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) return fallback;
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(raw)) return fallback;
  try {
    const origin = window.location.origin;
    const u = new URL(raw, origin);
    if (u.origin === origin && u.pathname === INVITE_PATH) return INVITE_PATH;
    if (u.origin !== origin || isAuthPath(u.pathname) || u.pathname === "/select-tenant") return fallback;
    const out = u.pathname + u.search + u.hash;
    // Segmen titik (`/.//x`, `/%2e//x`, `/a/..//x`) dinormalisasi URL menjadi `//x` (protocol-relative):
    // periksa ulang hasil akhir, bukan hanya input mentah.
    if (!out.startsWith("/") || out.startsWith("//") || out.includes("\\")) return fallback;
    return out;
  } catch {
    return fallback;
  }
}

export const loginUrl = (next: string): string => {
  const safe = safeNext(next);
  return safe === "/" ? "/login" : `/login?next=${encodeURIComponent(safe)}`;
};
