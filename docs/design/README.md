# Design system & app shell

Sumber: PRD §11 dan §7.21. Kode: `packages/ui` (`@erp/ui`) dan `web/src/shell`. Katalog komponen hidup: rute `/_catalog` (pengganti Storybook).
Istilah UI id↔en: [glossary.md](glossary.md). Screenshot: `screenshots/app-shell-desktop.png` (1440×900), `screenshots/app-shell-360.png` (360 px).

## Token (`packages/ui/src/tokens.css`)
- Warna sebagai CSS variables `--c-*` (bg, surface, fg, muted, border, primary, danger/success/warning/info + `-bg`), diekspos ke Tailwind 4
  lewat `@theme inline` (`bg-surface`, `text-muted`, `border-border`, `bg-primary`, `h-ctl`, `px-cell-x`, ...). Teks ≥ 4.5:1 (WCAG 2.2 AA).
- Tipografi: `--font-sans`, ukuran dasar 14 px. Radius: `--radius-sm/md/lg`. Bayangan: `--shadow-md/lg`.
- **Mode**: `<html data-theme="light|dark">`. **Kepadatan**: `<html data-density="comfortable|compact">` mengubah `--ctl-h`, `--cell-py/px`, `--gap`.
  API: `initTheme/setTheme/setDensity` (`@erp/ui`); preferensi disimpan di localStorage (try/catch). Jangan hardkod warna; pakai token.
- Web memakai: `@import "../../packages/ui/src/tokens.css"` dan `@source "../../packages/ui/src"` di `web/src/index.css`.

## Komponen dasar
Button (primary/secondary/ghost/danger), Input, Select (native, ringan), Dialog (Radix: fokus terjebak, Esc), Table (+Th/Td, kepadatan ikut token),
Tabs (Radix), Toast (Radix), Badge status (neutral/info/success/warning/danger). Teks komponen datang lewat props (paket ini tanpa i18n).

## App shell
Sidebar modular (ciut, kotak cari, favorit; ↑↓ Home End pindah item, ←/→ tutup/buka grup) • top bar (company/branch, pencarian global, notifikasi,
profil: tema, kepadatan, bahasa) • breadcrumb • command palette `Ctrl/⌘+K` (↑↓ Enter Esc). Di < 768 px sidebar menjadi drawer.
Menu = `STATIC_MENU` (`shell/menu.ts`), bentuk sama dengan `MenuNode` backend `menu_for`; `label` = kunci i18n. Ganti dengan respons API nanti.
Rute lazy per modul (`web/src/routes.tsx`, `modules/*`); router history minimal di `router.tsx`.

## Pola halaman (CORE-UX)
- **List**: judul + aksi utama di kanan • pencarian & filter di atas • Table (kolom angka rata kanan, `tabular-nums`) • Badge status • empty state dengan aksi.
- **Form**: judul + status bar alur (Draft → Menunggu Approval → Disetujui → Selesai/Batal) • tombol aksi sesuai status & permission • Tabs untuk bagian •
  validasi inline (`aria-invalid` + pesan) • konfirmasi Dialog untuk aksi berisiko.
- **Detail**: header ringkas (nomor, mitra, Badge) • Tabs isi • panel samping aktivitas/komentar/lampiran/riwayat.
Semua halaman: breadcrumb di atas, satu `h1`, bisa dioperasikan keyboard, teks via `@erp/i18n`.
