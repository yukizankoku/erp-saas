import type { ExportFile } from "./datasource";

/** Berkas dari respons `parseAs: "blob"`; nama dari `Content-Disposition` bila bentuknya aman. */
export function named(data: unknown, response: Response, fallback: string): ExportFile {
  const name = /filename="([\w.-]+)"/.exec(response.headers.get("content-disposition") ?? "");
  return { blob: data as Blob, filename: name?.[1] ?? fallback };
}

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
