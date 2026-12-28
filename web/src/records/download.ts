import type { ExportFile } from "./datasource";

export function download({ blob, filename }: ExportFile) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  // Dilepas setelah browser mulai mengunduh.
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
