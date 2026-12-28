import type { ApiClient, components } from "@erp/api-client";

export type CompanyRow = components["schemas"]["CompanyRead"];
export type CompanyPageData = components["schemas"]["CompanyPage"];
export type CompanyPatch = components["schemas"]["CompanyUpdate"];
export type LogoType = components["schemas"]["LogoUploadRequest"]["content_type"];
export type LogoTicket = components["schemas"]["LogoUploadResponse"];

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
    async companies(page = 1, pageSize = 50, q = ""): Promise<CompanyPageData> {
      const { data } = await client.GET("/api/v1/org/companies", { params: { query: { page, page_size: pageSize, ...searchParam(q) } } });
      return data ?? empty(pageSize);
    },
    async update(id: string, version: number, body: CompanyPatch): Promise<CompanyRow> {
      const { data } = await client.PATCH("/api/v1/org/companies/{company_id}", {
        params: { path: { company_id: id }, header: { "If-Match": String(version) } },
        body,
      });
      return data!; // non-2xx sudah dilempar klien
    },
    /** Soft delete (masuk Recycle Bin); company dengan cabang/gudang aktif → 409 `org.in_use`. */
    async remove(row: CompanyRow): Promise<void> {
      await client.DELETE("/api/v1/org/companies/{company_id}", {
        params: { path: { company_id: row.id }, header: { "If-Match": String(row.version) } },
      });
    },
    async logoUploadUrl(id: string, content_type: LogoType, size: number): Promise<LogoTicket> {
      const { data } = await client.POST("/api/v1/org/companies/{company_id}/logo/upload-url", {
        params: { path: { company_id: id } },
        body: { content_type, size },
      });
      return data!;
    },
    async logoUrl(id: string): Promise<string> {
      const { data } = await client.GET("/api/v1/org/companies/{company_id}/logo/download-url", {
        params: { path: { company_id: id } },
      });
      return data!.url;
    },
  };
}
export type OrgApi = ReturnType<typeof createOrgApi>;


export type Branch = components["schemas"]["BranchRead"];
export type BranchPage = components["schemas"]["BranchPage"];
export type Warehouse = components["schemas"]["WarehouseRead"];
export type WarehousePage = components["schemas"]["WarehousePage"];

/** `q` dikirim hanya bila tidak kosong (setelah dipangkas); backend memangkas dan membatasi 100 karakter. */
const searchParam = (q: string): { q?: string } => (q.trim() ? { q: q.trim() } : {});
const empty = (pageSize: number) => ({
  items: [],
  page: 1,
  page_size: pageSize,
  has_more: false,
  total: 0,
  total_exact: true,
  groups_truncated: false,
});
const companyHeader = (companyId: string): Record<string, string> => ({ "X-Company-Id": companyId });

/** Klien tipis cabang `/api/v1/org/branches`; non-2xx dilempar sebagai `ApiError`. Selalu terikat company aktif. */
export function createBranchApi(client: ApiClient["client"]) {
  return {
    async list(companyId: string, page = 1, pageSize = 50, q = ""): Promise<BranchPage> {
      const { data } = await client.GET("/api/v1/org/branches", {
        params: { query: { company_id: companyId, page, page_size: pageSize, ...searchParam(q) } },
        headers: companyHeader(companyId),
      });
      return data ?? empty(pageSize);
    },
    async remove(companyId: string, row: Branch): Promise<void> {
      await client.DELETE("/api/v1/org/branches/{branch_id}", {
        params: { path: { branch_id: row.id } },
        headers: { ...companyHeader(companyId), "If-Match": `"${row.version}"` },
      });
    },
  };
}
export type BranchApi = ReturnType<typeof createBranchApi>;

/** Klien tipis gudang `/api/v1/org/warehouses`. `branch_id` opsional (null = tanpa cabang). */
export function createWarehouseApi(client: ApiClient["client"]) {
  return {
    async list(companyId: string, page = 1, pageSize = 50, filter: { q?: string; branchId?: string } = {}): Promise<WarehousePage> {
      const { data } = await client.GET("/api/v1/org/warehouses", {
        params: { query: { company_id: companyId, page, page_size: pageSize, ...searchParam(filter.q ?? ""), ...(filter.branchId ? { branch_id: filter.branchId } : {}) } },
        headers: companyHeader(companyId),
      });
      return data ?? empty(pageSize);
    },
    async remove(companyId: string, row: Warehouse): Promise<void> {
      await client.DELETE("/api/v1/org/warehouses/{warehouse_id}", {
        params: { path: { warehouse_id: row.id } },
        headers: { ...companyHeader(companyId), "If-Match": `"${row.version}"` },
      });
    },
  };
}
export type WarehouseApi = ReturnType<typeof createWarehouseApi>;

/** Semua halaman (untuk dropdown), maks 20 halaman × 200. */
async function listAll<T>(load: (page: number, pageSize: number) => Promise<{ items: T[]; has_more: boolean }>): Promise<T[]> {
  const all: T[] = [];
  for (let p = 1; p <= 20; p++) {
    const res = await load(p, 200);
    all.push(...res.items);
    if (!res.has_more) break;
  }
  return all;
}
export const listAllBranches = (api: BranchApi, companyId: string): Promise<Branch[]> => listAll((p, size) => api.list(companyId, p, size));
export const listAllWarehouses = (api: WarehouseApi, companyId: string): Promise<Warehouse[]> => listAll((p, size) => api.list(companyId, p, size));
