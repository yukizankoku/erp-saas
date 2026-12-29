import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

import { isForbidden } from "../auth/errors";

export type Series = components["schemas"]["SeriesRead"];
export type SeriesPage = components["schemas"]["SeriesPage"];
export type SeriesCreate = components["schemas"]["SeriesCreate"];
export type SeriesUpdate = components["schemas"]["SeriesUpdate"];
export type PreviewRequest = components["schemas"]["PreviewRequest"];
export type ResetPeriod = Series["reset_period"];

export const RESET_PERIODS: ResetPeriod[] = ["never", "yearly", "monthly"];
export const DOC_TYPE_RE = /^[a-z][a-z0-9_.]{0,63}$/;

export interface SeriesFilter {
  companyId: string;
  branchId?: string;
  docType?: string;
  active?: boolean;
}

/** Token tahun/bulan yang wajib ada agar nomor tidak berulang antar periode (ADR 0011 §2). */
export function missingResetToken(pattern: string, reset: ResetPeriod): "yearly" | "monthly" | null {
  const year = pattern.includes("{YYYY}") || pattern.includes("{YY}");
  if (reset === "yearly" && !year) return "yearly";
  if (reset === "monthly" && !(year && pattern.includes("{MM}"))) return "monthly";
  return null;
}

/** Klien tipis `/api/v1/numbering`; `X-Company-Id` = company aktif. Non-2xx dilempar sebagai `ApiError`. */
export function createNumberingApi(client: ApiClient["client"]) {
  const headers = (companyId: string): Record<string, string> => ({ "X-Company-Id": companyId });
  return {
    async list(filter: SeriesFilter, page: number, pageSize: number): Promise<SeriesPage> {
      const { data } = await client.GET("/api/v1/numbering/series", {
        params: {
          query: {
            company_id: filter.companyId,
            page,
            page_size: pageSize,
            ...(filter.branchId ? { branch_id: filter.branchId } : {}),
            ...(filter.docType ? { doc_type: filter.docType } : {}),
            ...(filter.active === undefined ? {} : { active: filter.active }),
          },
        },
        headers: headers(filter.companyId),
      });
      return data!; // non-2xx sudah dilempar klien
    },
    /** Jenis dokumen yang dikenal aplikasi (saran isian; jenis lain tetap boleh diketik). */
    async docTypes(companyId: string): Promise<string[]> {
      const { data } = await client.GET("/api/v1/numbering/doc-types", { headers: headers(companyId) });
      return data!.items;
    },
    async get(companyId: string, id: string): Promise<Series> {
      const { data } = await client.GET("/api/v1/numbering/series/{series_id}", {
        params: { path: { series_id: id } },
        headers: headers(companyId),
      });
      return data!;
    },
    async create(body: SeriesCreate): Promise<void> {
      await client.POST("/api/v1/numbering/series", { body, headers: headers(body.company_id) });
    },
    async update(row: Series, body: SeriesUpdate): Promise<Series> {
      const { data } = await client.PATCH("/api/v1/numbering/series/{series_id}", {
        params: { path: { series_id: row.id }, header: { "If-Match": `"${row.version}"` } },
        headers: headers(row.company_id),
        body,
      });
      return data!;
    },
    async preview(body: PreviewRequest): Promise<string> {
      const { data } = await client.POST("/api/v1/numbering/preview", { body, headers: headers(body.company_id) });
      return data!.sample;
    },
    /**
     * Web belum punya sumber izin per user. Pratinjau memerlukan `core.numbering.configure` dan tidak
     * menulis apa pun, jadi dipakai sebagai uji izin: 403 → hanya-baca; 404/422 berarti izin lolos;
     * begitu pula `plan.read_only` (server mengecek izin lebih dulu).
     */
    async canConfigure(companyId: string): Promise<boolean> {
      try {
        await this.preview({ company_id: companyId, pattern: "{SEQ}", reset_period: "never" });
        return true;
      } catch (e) {
        if (isForbidden(e)) return false;
        if (e instanceof ApiError && (e.code === "plan.read_only" || e.status === 404 || e.status === 422)) return true;
        throw e;
      }
    },
  };
}
export type NumberingApi = ReturnType<typeof createNumberingApi>;
