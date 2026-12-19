import type { ApiClient, components } from "@erp/api-client";

export type CompanyRow = components["schemas"]["CompanyRead"];
export type CompanyPageData = components["schemas"]["CompanyPage"];
export type CompanyInput = components["schemas"]["CompanyCreate"];
export type CompanyPatch = components["schemas"]["CompanyUpdate"];

/** NPWP disamarkan di UI (keputusan PO): hanya 4 digit terakhir yang terlihat. */
export function maskNpwp(npwp: string | null | undefined): string {
  if (!npwp) return "";
  const digits = npwp.replace(/\D/g, "");
  if (digits.length <= 4) return "*".repeat(digits.length);
  return `${"*".repeat(digits.length - 4)}${digits.slice(-4)}`;
}

/** Klien tipis `/api/v1/org/companies`; non-2xx dilempar sebagai `ApiError`. */
export function createOrgApi(client: ApiClient["client"]) {
  return {
    async companies(page = 1, pageSize = 50): Promise<CompanyPageData> {
      const { data } = await client.GET("/api/v1/org/companies", { params: { query: { page, page_size: pageSize } } });
      return data ?? { items: [], page: 1, page_size: pageSize, has_more: false };
    },
    async create(body: CompanyInput): Promise<void> {
      await client.POST("/api/v1/org/companies", { body });
    },
    async update(id: string, version: number, body: CompanyPatch): Promise<void> {
      await client.PATCH("/api/v1/org/companies/{company_id}", {
        params: { path: { company_id: id }, header: { "If-Match": String(version) } },
        body,
      });
    },
  };
}
export type OrgApi = ReturnType<typeof createOrgApi>;
