/**
 * Token undangan (`/accept-invite#token=…`) dibuang dari URL sebelum render pertama, seperti token reset
 * (`resetToken.ts`), dan hanya disimpan di memori. Tetap ada selama penerima masuk lewat halaman login.
 */
let captured: string | null = null;

export const INVITE_PATH = "/accept-invite";

export function captureInviteToken(): void {
  if (window.location.pathname !== INVITE_PATH) return;
  const token = new URLSearchParams(window.location.hash.slice(1)).get("token");
  if (token === null) return;
  captured = token;
  window.history.replaceState(window.history.state, "", INVITE_PATH);
}

/** Tidak mengosongkan saat dibaca (StrictMode memanggil inisialisasi 2×); lihat `clearInviteToken`. */
export function takeInviteToken(): string {
  captureInviteToken();
  return captured ?? "";
}

export function clearInviteToken(): void {
  captured = null;
}
