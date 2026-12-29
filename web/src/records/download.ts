import type { ExportFile } from "./datasource";

/** Server menandai berkasnya `Content-Disposition: attachment`, jadi halaman ini tidak ditinggalkan. */
export function openDownload(url: string, filename = "") {
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
}

export function download({ blob, filename }: ExportFile) {
  const url = URL.createObjectURL(blob);
  openDownload(url, filename);
  // Dilepas setelah browser mulai mengunduh.
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
