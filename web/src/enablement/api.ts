import type { ApiClient, components } from "@erp/api-client";
import { ApiError } from "@erp/api-client";

export type ModuleInfo = components["schemas"]["ModuleRead"];

export const isForbidden = (e: unknown): boolean => e instanceof ApiError && e.status === 403;

/** Klien tipis `/api/v1/modules`; non-2xx dilempar sebagai `ApiError`. `companyId` dikirim sebagai `X-Company-Id`. */
export function createModulesApi(client: ApiClient["client"]) {
  const headers = (companyId?: string): Record<string, string> => (companyId ? { "X-Company-Id": companyId } : {});
  return {
    async list(companyId?: string): Promise<ModuleInfo[]> {
      const { data } = await client.GET("/api/v1/modules", { headers: headers(companyId) });
      return data ?? [];
    },
    /** `scope: "company"` mengubah override company aktif; `"tenant"` mengubah level tenant. */
    async setEnabled(code: string, enabled: boolean, scope: "tenant" | "company", companyId?: string): Promise<ModuleInfo | undefined> {
      const { data } = await client.PUT("/api/v1/modules/{module_code}/enabled", {
        params: { path: { module_code: code } },
        headers: headers(companyId),
        body: scope === "company" && companyId ? { enabled, company_id: companyId } : { enabled },
      });
      return data;
    },
  };
}
export type ModulesApi = ReturnType<typeof createModulesApi>;
