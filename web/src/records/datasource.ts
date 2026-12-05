import type { ModelMeta, Row } from "./meta";

export interface ListQuery {
  /** 1-based. */
  page: number;
  pageSize: number;
  search: string;
  /** key field → nilai (select/boolean: sama persis; lainnya: mengandung). */
  filters: Record<string, string>;
  sort: { key: string; dir: "asc" | "desc" } | null;
}
export interface ListPage {
  rows: Row[];
  total: number;
}
/** Antarmuka sumber data list; implementasi API menyusul (part B). */
export interface ListDataSource {
  fetchPage(q: ListQuery): Promise<ListPage>;
}

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));

/** Implementasi in-memory (demo/test): filter, cari, urut, paging. */
export function createMemoryDataSource(model: ModelMeta, all: Row[], latencyMs = 0): ListDataSource {
  const textKeys = model.fields.filter((f) => f.type === "text" || f.type === "reference").map((f) => f.key);
  const exact = new Set(model.fields.filter((f) => f.type === "select" || f.type === "boolean").map((f) => f.key));
  return {
    async fetchPage(q) {
      if (latencyMs) await new Promise((r) => setTimeout(r, latencyMs));
      const needle = q.search.trim().toLowerCase();
      let rows = all.filter((r) => {
        if (needle && !textKeys.some((k) => str(r[k]).toLowerCase().includes(needle))) return false;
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
      const start = (q.page - 1) * q.pageSize;
      return { rows: rows.slice(start, start + q.pageSize), total: rows.length };
    },
  };
}
