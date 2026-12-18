import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

export type DeletedItem = components["schemas"]["DeletedItem"];
export type DeletedPage = components["schemas"]["DeletedPage"];

/** Klien tipis `/api/v1/recycle-bin` (ADR 0013 addendum); non-2xx dilempar sebagai `ApiError`. */
export function createRecycleApi(client: ApiClient["client"]) {
  return {
    async list(opts: { model?: string; page?: number; pageSize?: number } = {}): Promise<DeletedPage> {
      const { data } = await client.GET("/api/v1/recycle-bin", {
        params: { query: { model: opts.model || undefined, page: opts.page ?? 1, page_size: opts.pageSize ?? 50 } },
      });
      return data ?? { items: [], page: 1, page_size: opts.pageSize ?? 50, has_more: false };
    },
    async restore(item: Pick<DeletedItem, "model" | "id">): Promise<void> {
      await client.POST("/api/v1/recycle-bin/{model}/{record_id}/restore", {
        params: { path: { model: item.model, record_id: item.id } },
      });
    },
  };
}
export type RecycleApi = ReturnType<typeof createRecycleApi>;

export const isForbidden = (e: unknown): boolean => e instanceof ApiError && e.status === 403;
