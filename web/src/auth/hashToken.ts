/**
 * Token sekali pakai dari tautan email (`<path>#token=…`). Dibuang dari URL sebelum render pertama (dipanggil di
 * `main.tsx`), seperti token reset (`resetToken.ts`), dan hanya disimpan di memori.
 */
export function hashToken(path: string) {
  let captured: string | null = null;
  const capture = (): void => {
    if (window.location.pathname !== path) return;
    const token = new URLSearchParams(window.location.hash.slice(1)).get("token");
    if (token === null) return;
    captured = token;
    window.history.replaceState(window.history.state, "", path);
  };
  return {
    capture,
    /** Tidak mengosongkan saat dibaca (StrictMode memanggil inisialisasi 2×); lihat `clear`. */
    take: (): string => {
      capture();
      return captured ?? "";
    },
    clear: (): void => {
      captured = null;
    },
  };
}
