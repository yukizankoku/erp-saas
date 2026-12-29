/** Sumber metadata & data list dari API (ADR 0019 §2–§3). */
import { ApiError } from "@erp/api-client";
import type { ApiClient } from "@erp/api-client";

import { flattenCustom, nestCustom } from "./custom";
import type { ExportFile, ImportOptions, ImportReport, ImportSource, ListDataSource, ListQuery } from "./datasource";
import { groupableFields, isSortable } from "./meta";
import type { FieldMeta, LookupItem, LookupSource, ModelMeta, Row } from "./meta";
import { metaCacheEpoch, metaCacheKey, readMetaCache, writeMetaCache } from "./metaCache";
import { parseModelMeta } from "./parseMeta";

type Client = ApiClient["client"];
/** Tenant tanpa company (mis. sebelum company pertama dibuat): header tidak dikirim. */
export const companyHeaders = (companyId: string): Record<string, string> => (companyId ? { "X-Company-Id": companyId } : {});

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
          headers: { ...companyHeaders(companyId), ...(hit ? { "If-None-Match": hit.etag } : {}) },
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
      return /^-?\d+(\.\d+)?$/.test(v) && (f.scale === undefined || (v.split(".")[1] ?? "").length <= f.scale);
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

/** Operator: `contains` untuk teks (sebagian) atau pilihan ganda (memuat opsi) bila ditawarkan, selain itu `eq`. */
export function filterTerm(f: FieldMeta, raw: string): [string, string] | null {
  const value = f.type === "text" ? raw.trim().slice(0, Q_MAX) : raw.trim();
  if (!f.filterable || !value || !validValue(f, value)) return null;
  const op = (f.type === "text" || f.multiple) && f.filterOps?.includes("contains") ? "contains" : f.filterOps?.includes("eq") ? "eq" : null;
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

function named(data: unknown, response: Response, fallback: string): ExportFile {
  const name = /filename="([\w.-]+)"/.exec(response.headers.get("content-disposition") ?? "");
  return { blob: data as Blob, filename: name?.[1] ?? fallback };
}

/** Impor daftar (ADR 0015 bagian B2): berkas mentah sebagai body, bukan multipart. */
function createApiImportSource({ client, meta, companyId }: ApiListOptions): ImportSource {
  const path = `/api/v1${meta.endpoints?.base}/import` as "/api/v1/org/branches/import";
  const init = (file: File, { mode, map }: ImportOptions, dryRun: boolean) => ({
    headers: { ...companyHeaders(companyId), "Content-Type": "application/octet-stream" },
    body: file as unknown as string,
    bodySerializer: (body: unknown) => body as BodyInit,
    params: { query: { dry_run: dryRun, mode, ...(map ? { map: [...map].map(([i, key]) => `${i}:${key}`) } : {}) } },
  });
  return {
    async template() {
      const { data, response } = await client.GET(`${path}/template` as "/api/v1/org/branches/import/template", {
        headers: companyHeaders(companyId),
        parseAs: "blob",
      });
      return named(data, response, "template.xlsx");
    },
    async run(file, options, dryRun) {
      const { data } = await client.POST(path, init(file, options, dryRun));
      return data as ImportReport;
    },
    async errorFile(file, options) {
      const { params, ...rest } = init(file, options, true);
      const { data, response } = await client.POST(path, {
        ...rest,
        params: { query: { ...params.query, result: "error_file" } },
        parseAs: "blob",
      });
      return named(data, response, "errors.xlsx");
    },
  };
}

export function createApiListDataSource({ client, meta, companyId, minQ = 2 }: ApiListOptions): ListDataSource {
  const base = meta.endpoints?.base;
  return {
    ...(base && meta.actions?.import ? { importer: createApiImportSource({ client, meta, companyId }) } : {}),
    maxPageSize: API_MAX_PAGE_SIZE,
    async fetchPage(q) {
      if (!base) throw new Error("model has no list endpoint");
      // Path datang dari metadata (sudah divalidasi di `parseModelMeta`); tipe mengikuti salah satu endpoint list.
      const { data } = await client.GET(`/api/v1${base}` as "/api/v1/org/branches", {
        params: { query: { ...(companyId ? { company_id: companyId } : ({} as { company_id: string })), ...listQueryParams(meta, q, minQ) } },
        headers: companyHeaders(companyId),
      });
      const items = ((data?.items ?? []) as unknown as Row[]).map((r) => flattenCustom(r, meta));
      const seen = (q.page - 1) * Math.min(q.pageSize, API_MAX_PAGE_SIZE) + items.length;
      return {
        rows: items,
        total: data?.total ?? seen + (data?.has_more ? 1 : 0),
        totalExact: data?.total_exact !== false,
        ...(data?.groups ? { groups: data.groups.map((g) => ({ key: g.key ?? "", label: g.label, count: g.count })) } : {}),
      };
    },
    async exportFile(q, columns, format): Promise<ExportFile> {
      if (!base) throw new Error("model has no list endpoint");
      const paging = ["page", "page_size", "group_by"];
      const query = Object.fromEntries(Object.entries(listQueryParams(meta, q, minQ)).filter(([k]) => !paging.includes(k)));
      const { data, response } = await client.GET(`/api/v1${base}/export` as "/api/v1/org/branches/export", {
        params: { query: { ...query, format, columns: columns.join(",") } },
        headers: companyHeaders(companyId),
        parseAs: "blob",
      });
      return named(data, response, `export.${format}`);
    },
  };
}

export const LOOKUP_PAGE_SIZE = 20;

export interface ApiLookupSource extends LookupSource {
  search(q: string, pageSize?: number): Promise<LookupItem[]>;
  resolve(id: string): Promise<LookupItem>;
}

/** Lookup field `reference` lewat endpoint list model target (ADR 0019 §3). */
export function createApiLookupSource({ client, meta, companyId, minQ = 1 }: ApiListOptions): ApiLookupSource {
  const base = meta.endpoints?.base;
  const searchable = meta.fields.some((f) => f.searchable);
  const item = (row: Row): LookupItem => {
    const id = String(row[meta.idKey ?? "id"]);
    const title = String(row[meta.titleField ?? "name"] ?? id);
    return { id, label: typeof row.code === "string" && row.code !== title ? `${row.code} — ${title}` : title };
  };
  return {
    async search(q, pageSize = LOOKUP_PAGE_SIZE) {
      const needle = q.trim().slice(0, Q_MAX);
      const { data } = await client.GET(`/api/v1${base}` as "/api/v1/org/branches", {
        params: {
          query: { company_id: companyId, page: 1, page_size: pageSize, ...(searchable && needle.length >= minQ ? { q: needle } : {}) },
        },
        headers: companyHeaders(companyId),
      });
      return ((data?.items ?? []) as unknown as Row[]).map(item);
    },
    async resolve(id) {
      const { data } = await client.GET(`/api/v1${base}/${encodeURIComponent(id)}` as "/api/v1/org/branches", {
        headers: companyHeaders(companyId),
      } as never);
      return item(data as unknown as Row);
    },
  };
}

export interface RecordSource {
  get(id: string): Promise<Row>;
  create(body: Row): Promise<Row>;
  update(id: string, version: unknown, body: Row): Promise<Row>;
}

export interface ApiRecordSource extends RecordSource {
  /** Aksi workflow: `POST {base}/{id}/{endpoint}`; mengembalikan record sesudah aksi. */
  act(id: string, endpoint: string, version: unknown): Promise<Row>;
  remove(id: string, version: unknown): Promise<void>;
}

/** GET satu / POST / PATCH / DELETE (`If-Match`) pada `endpoints.base` model. Field kustom memakai key `cf.*`. */
export function createApiRecordSource({ client, meta, companyId }: Omit<ApiListOptions, "minQ">): ApiRecordSource {
  const base = `/api/v1${meta.endpoints?.base}`;
  const one = (id: string) => `${base}/${encodeURIComponent(id)}` as "/api/v1/org/branches/{branch_id}";
  const headers = companyHeaders(companyId);
  const scoped = meta.fields.some((f) => f.key === "company_id") ? { company_id: companyId } : {};
  return {
    async get(id) {
      const { data } = await client.GET(one(id), { headers } as never);
      return flattenCustom(data as unknown as Row, meta);
    },
    async create(body) {
      const { data } = await client.POST(base as "/api/v1/org/branches", { headers, body: { ...scoped, ...nestCustom(body) } as never });
      return flattenCustom(data as unknown as Row, meta);
    },
    async update(id, version, body) {
      const { data } = await client.PATCH(one(id), { headers: { ...headers, "If-Match": `"${String(version)}"` }, body: nestCustom(body) } as never);
      return flattenCustom(data as unknown as Row, meta);
    },
    async act(id, endpoint, version) {
      const url = `${one(id)}/${endpoint}` as "/api/v1/org/branches";
      const { data } = await client.POST(url, { headers: { ...headers, "If-Match": `"${String(version)}"` } } as never);
      return flattenCustom(data as unknown as Row, meta);
    },
    async remove(id, version) {
      await client.DELETE(one(id), { headers: { ...headers, "If-Match": `"${String(version)}"` } } as never);
    },
  };
}
