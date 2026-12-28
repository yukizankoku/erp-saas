import type { components } from "@erp/api-client";

import type { LookupItem, LookupSource, ModelMeta, Row } from "./meta";

export interface ListQuery {
  /** 1-based. */
  page: number;
  pageSize: number;
  search: string;
  /** key field → nilai (select/boolean: sama persis; lainnya: mengandung). */
  filters: Record<string, string>;
  sort: { key: string; dir: "asc" | "desc" } | null;
  /** Kelompokkan per field; baris diurutkan per grup (lalu `sort` di dalam grup). */
  groupBy?: string | null;
}
export interface GroupInfo {
  /** Nilai mentah field ("" = kosong). */
  key: string;
  label: string;
  /** Jumlah baris grup di seluruh hasil (bukan hanya halaman ini). */
  count: number;
}
export interface ListPage {
  rows: Row[];
  total: number;
  /** `false` = `total` hanya batas bawah (server berhenti menghitung). */
  totalExact?: boolean;
  /** Hanya bila groupBy: grup yang muncul di halaman ini, urut sesuai baris. */
  groups?: GroupInfo[];
}
export type ExportFormat = "xlsx" | "csv";
export interface ExportFile {
  blob: Blob;
  filename: string;
}
export type ImportReport = components["schemas"]["ImportReport"];
export interface ImportOptions {
  mode: ImportReport["mode"];
  /** Nomor kolom berkas (0 = pertama) → kunci field; tak diisi = server mencocokkan judul kolom. */
  map?: Map<number, string>;
}
export interface ImportSource {
  template(): Promise<ExportFile>;
  /** Berkas dikirim ulang di tiap langkah (server tidak menyimpannya). `dryRun` = periksa saja. */
  run(file: File, options: ImportOptions, dryRun: boolean): Promise<ImportReport>;
  errorFile(file: File, options: ImportOptions): Promise<ExportFile>;
}
/** Antarmuka sumber data list (in-memory di bawah; API di `api.ts`). */
export interface ListDataSource {
  /** Ukuran halaman terbesar yang diterima sumber; tak diisi = bebas. */
  maxPageSize?: number;
  fetchPage(q: ListQuery): Promise<ListPage>;
  /** Berkas berisi semua baris hasil `q` (tanpa paging) dengan kolom `columns`; tak diisi = belum didukung. */
  exportFile?(q: ListQuery, columns: string[], format: ExportFormat): Promise<ExportFile>;
  importer?: ImportSource;
}

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));

/** Implementasi in-memory (demo/test): filter, cari, urut, paging. */
export function createMemoryDataSource(model: ModelMeta, all: Row[], latencyMs = 0): ListDataSource {
  const byKey = new Map(model.fields.map((f) => [f.key, f]));
  // Teks yang dicari/dikelompokkan: reference memakai labelField.
  const textOf = (r: Row, k: string) => {
    const f = byKey.get(k);
    return str(f?.type === "reference" && f.ref ? r[f.ref.labelField] ?? r[k] : r[k]);
  };
  const textKeys = model.fields.filter((f) => f.type === "text" || f.type === "reference").map((f) => f.key);
  const exact = new Set(model.fields.filter((f) => f.type === "select" || f.type === "boolean").map((f) => f.key));
  return {
    async fetchPage(q) {
      if (latencyMs) await new Promise((r) => setTimeout(r, latencyMs));
      const needle = q.search.trim().toLowerCase();
      let rows = all.filter((r) => {
        if (needle && !textKeys.some((k) => textOf(r, k).toLowerCase().includes(needle))) return false;
        return Object.entries(q.filters).every(([k, v]) =>
          !v ? true : exact.has(k) ? str(r[k]) === v : str(r[k]).toLowerCase().includes(v.toLowerCase()),
        );
      });
      if (q.sort) {
        const { key, dir } = q.sort;
        const sign = dir === "asc" ? 1 : -1;
        const num = model.fields.find((f) => f.key === key)?.type;
        const isNum = num === "number" || num === "money";
        rows = [...rows].sort((a, b) =>
          isNum ? sign * (Number(a[key]) - Number(b[key])) : sign * str(a[key]).localeCompare(str(b[key])),
        );
      }
      const gk = q.groupBy && byKey.has(q.groupBy) ? q.groupBy : null;
      if (gk) {
        const counts = new Map<string, number>();
        for (const r of rows) counts.set(str(r[gk]), (counts.get(str(r[gk])) ?? 0) + 1);
        rows = [...rows].sort((a, b) => textOf(a, gk).localeCompare(textOf(b, gk)));
        const start = (q.page - 1) * q.pageSize;
        const pageRows = rows.slice(start, start + q.pageSize);
        const groups: GroupInfo[] = [];
        for (const r of pageRows) {
          const key = str(r[gk]);
          if (!groups.some((g) => g.key === key)) groups.push({ key, label: textOf(r, gk), count: counts.get(key) ?? 0 });
        }
        return { rows: pageRows, total: rows.length, groups };
      }
      const start = (q.page - 1) * q.pageSize;
      return { rows: rows.slice(start, start + q.pageSize), total: rows.length };
    },
  };
}

/** Pencarian in-memory untuk field reference (demo/test). */
export function createMemoryLookupSource(items: LookupItem[], latencyMs = 0, limit = 20): LookupSource {
  return {
    async search(q) {
      if (latencyMs) await new Promise((r) => setTimeout(r, latencyMs));
      const n = q.trim().toLowerCase();
      return items.filter((i) => !n || i.label.toLowerCase().includes(n)).slice(0, limit);
    },
  };
}
