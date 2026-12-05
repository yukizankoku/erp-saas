/** Preferensi tampilan: tema & kepadatan, ditulis ke atribut data-* di root (lihat tokens.css). */
export type Theme = "light" | "dark";
export type Density = "comfortable" | "compact";

const KEY_THEME = "erp.theme";
const KEY_DENSITY = "erp.density";

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function write(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* penyimpanan diblokir: preferensi hanya berlaku di sesi ini */
  }
}

export function getTheme(root: HTMLElement = document.documentElement): Theme {
  return root.dataset.theme === "dark" ? "dark" : "light";
}
export function getDensity(root: HTMLElement = document.documentElement): Density {
  return root.dataset.density === "compact" ? "compact" : "comfortable";
}
export function setTheme(theme: Theme, root: HTMLElement = document.documentElement) {
  root.dataset.theme = theme;
  write(KEY_THEME, theme);
}
export function setDensity(density: Density, root: HTMLElement = document.documentElement) {
  root.dataset.density = density;
  write(KEY_DENSITY, density);
}
/** Terapkan preferensi tersimpan (atau preferensi sistem untuk tema) saat aplikasi mulai. */
export function initTheme(root: HTMLElement = document.documentElement) {
  const t = read(KEY_THEME);
  const dark = t ? t === "dark" : typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "dark" : "light";
  root.dataset.density = read(KEY_DENSITY) === "compact" ? "compact" : "comfortable";
}
