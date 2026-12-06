/**
 * Token reset password dibuang dari URL **sebelum render pertama** (dipanggil di `main.tsx`), agar tidak
 * ikut di header Referer permintaan chunk lazy / `/auth/refresh`, riwayat, atau bookmark.
 * Token disimpan di memori modul dan diambil sekali oleh halaman reset.
 */
let captured: string | null = null;

export const RESET_PATH = "/reset-password";

export function captureResetToken(): void {
  if (window.location.pathname !== RESET_PATH) return;
  const params = new URLSearchParams(window.location.search);
  const token = params.get("token");
  if (token === null) return;
  captured = token;
  params.delete("token");
  const qs = params.toString();
  window.history.replaceState(window.history.state, "", RESET_PATH + (qs ? `?${qs}` : "") + window.location.hash);
}

/**
 * Baca token yang ditangkap (fallback: tangkap dari URL bila `captureResetToken` belum dipanggil).
 * Tidak mengosongkan saat dibaca — inisialisasi state dipanggil 2× di StrictMode; panggil
 * `clearResetToken` setelah reset berhasil.
 */
export function takeResetToken(): string {
  if (captured === null) captureResetToken();
  return captured ?? "";
}

export function clearResetToken(): void {
  captured = null;
}
