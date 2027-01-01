import type { ApiClient, components } from "@erp/api-client";

import type { ExportFile, ExportFormat } from "../records/datasource";
import { named } from "../records/download";

export type TenantPlan = components["schemas"]["TenantPlanRead"];

/** Klien tipis `GET /api/v1/tenant/plan`; non-2xx dilempar sebagai `ApiError`. */
export async function fetchTenantPlan(client: ApiClient["client"]): Promise<TenantPlan> {
  const { data } = await client.GET("/api/v1/tenant/plan");
  if (!data) throw new Error("empty plan response");
  return data;
}

export type ExportSources = components["schemas"]["ExportSourcesRead"];

/** Path ekspor dirangkai dari respons: hanya bentuk `/<modul>/<entitas>` yang diterima. */
const BASE_RE = /^\/[a-z0-9-]+\/[a-z0-9-]+$/;

export async function fetchExportSources(client: ApiClient["client"]): Promise<ExportSources> {
  const { data } = await client.GET("/api/v1/meta/exports");
  if (!data) throw new Error("empty export list response");
  return { archived: data.archived, items: data.items.filter((i) => BASE_RE.test(i.base)) };
}

/** Langsung ke rute ekspor, tanpa daftar/metadata: baris dan kolom default server. */
export async function fetchExportFile(client: ApiClient["client"], base: string, format: ExportFormat): Promise<ExportFile> {
  // Tipe mengikuti salah satu rute ekspor; bentuk query-nya sama.
  const { data, response } = await client.GET(`/api/v1${base}/export` as "/api/v1/org/branches/export", {
    params: { query: { format } },
    parseAs: "blob",
  });
  return named(data, response, `export.${format}`);
}
