import type { ApiClient, components } from "@erp/api-client";

export type TenantPlan = components["schemas"]["TenantPlanRead"];

/** Klien tipis `GET /api/v1/tenant/plan`; non-2xx dilempar sebagai `ApiError`. */
export async function fetchTenantPlan(client: ApiClient["client"]): Promise<TenantPlan> {
  const { data } = await client.GET("/api/v1/tenant/plan");
  if (!data) throw new Error("empty plan response");
  return data;
}
