/** Sumber metadata & data list dari API (ADR 0019 §2–§3). */
import { ApiError } from "@erp/api-client";
import type { ApiClient } from "@erp/api-client";

import type { ListDataSource, ListQuery } from "./datasource";
import { groupableFields, isSortable } from "./meta";
import type { FieldMeta, ModelMeta, Row } from "./meta";
import { metaCacheEpoch, metaCacheKey, readMetaCache, writeMetaCache } from "./metaCache";
import { parseModelMeta } from "./parseMeta";

type Client = ApiClient["client"];

export interface MetaScope {
  tenantId: string | null;
  companyId: string;
}

export function createApiMetaSource(client: Client) {
  return {
    /** Selalu revalidasi ke server (`If-None-Match`); 304 → metadata di memori. */
    async get(modelKey: string, { tenantId, companyId }: MetaScope): Promise<ModelMeta> {
      const key = metaCacheKey(tenantId, companyId, modelKey);
      const hit = readMetaCache(key);
      const since = metaCacheEpoch();
      try {
        const { data, response } = await client.GET("/api/v1/meta/models/{model_key}", {
          params: { path: { model_key: modelKey } },
          headers: { "X-Company-Id": companyId, ...(hit ? { "If-None-Match": hit.etag } : {}) },
          cache: "no-store",
        });
        const meta = parseModelMeta(data);
        const etag = response.headers.get("etag");
        if (etag) writeMetaCache(key, { etag, meta }, since);
        return meta;
      } catch (e) {
        // Klien melempar semua non-2xx, termasuk 304 Not Modified.
        if (hit && e instanceof ApiError && e.status === 304) return hit.meta;
        throw e;
      }
    },
  };
}

export const API_MAX_PAGE_SIZE = 200;
const Q_MAX = 100;
const VALUE_MAX = 200;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Nilai yang pasti ditolak server (422) dibuang: view tersimpan basi atau input belum lengkap. */
function validValue(f: FieldMeta, v: string): boolean {
  switch (f.type) {
    case "boolean":
      return v === "true" || v === "false";
    case "select":
      return !!f.options?.some((o) => o.value === v);
    case "number":
    case "money":
      return /^-?\d+(\.\d+)?$/.test(v);
    case "date":
      return /^\d{4}-\d{2}-\d{2}$/.test(v) && !Number.isNaN(Date.parse(v));
    case "datetime":
      return /^\d{4}-\d{2}-\d{2}/.test(v) && !Number.isNaN(Date.parse(v));
    case "reference":
      return UUID.test(v);
    default:
      return v.length <= VALUE_MAX && !v.includes("\0");
  }
}

/** Operator: `contains` untuk teks bila ditawarkan, selain itu `eq`. */
export function filterTerm(f: FieldMeta, raw: string): [string, string] | null {
  const value = f.type === "text" ? raw.trim().slice(0, Q_MAX) : raw.trim();
  if (!f.filterable || !value || !validValue(f, value)) return null;
  const op = f.type === "text" && f.filterOps?.includes("contains") ? "contains" : f.filterOps?.includes("eq") ? "eq" : null;
  return op ? [`filter[${f.key}][${op}]`, value] : null;
}

/** Parameter query grammar standar; hanya field yang diizinkan metadata (selain itu 422). */
export function listQueryParams(meta: ModelMeta, q: ListQuery, minQ: number): Record<string, string | number> {
  const byKey = new Map(meta.fields.map((f) => [f.key, f]));
  const out: Record<string, string | number> = { page: q.page, page_size: Math.min(q.pageSize, API_MAX_PAGE_SIZE) };
  const needle = q.search.trim().slice(0, Q_MAX);
  if (needle.length >= minQ && meta.fields.some((f) => f.searchable)) out.q = needle;
  const sorted = q.sort ? byKey.get(q.sort.key) : undefined;
  if (q.sort && sorted && isSortable(sorted)) out.sort = `${q.sort.dir === "desc" ? "-" : ""}${sorted.key}`;
  if (q.groupBy && groupableFields(meta, () => true).some((f) => f.key === q.groupBy)) out.group_by = q.groupBy;
  for (const [key, raw] of Object.entries(q.filters)) {
    const f = byKey.get(key);
    const term = f && filterTerm(f, raw);
    if (term) out[term[0]] = term[1];
  }
  return out;
}

export interface ApiListOptions {
  client: Client;
  meta: ModelMeta;
  companyId: string;
  /** Panjang minimum `q` yang diterima endpoint (grammar baku 2; endpoint org 1). */
  minQ?: number;
}

export function createApiListDataSource({ client, meta, companyId, minQ = 2 }: ApiListOptions): ListDataSource {
  const base = meta.endpoints?.base;
  return {
    maxPageSize: API_MAX_PAGE_SIZE,
    async fetchPage(q) {
      if (!base) throw new Error("model has no list endpoint");
      // Path datang dari metadata (sudah divalidasi di `parseModelMeta`); tipe mengikuti salah satu endpoint list.
      const { data } = await client.GET(`/api/v1${base}` as "/api/v1/org/branches", {
        params: { query: { company_id: companyId, ...listQueryParams(meta, q, minQ) } },
        headers: { "X-Company-Id": companyId },
      });
      const items = (data?.items ?? []) as unknown as Row[];
      const seen = (q.page - 1) * Math.min(q.pageSize, API_MAX_PAGE_SIZE) + items.length;
      return {
        rows: items,
        total: data?.total ?? seen + (data?.has_more ? 1 : 0),
        totalExact: data?.total_exact !== false,
        ...(data?.groups ? { groups: data.groups.map((g) => ({ key: g.key ?? "", label: g.label, count: g.count })) } : {}),
      };
    },
  };
}
