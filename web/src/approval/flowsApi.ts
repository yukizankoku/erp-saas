import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

export type Flow = components["schemas"]["FlowRead"];
export type FlowPage = components["schemas"]["FlowPage"];
export type FlowDetail = components["schemas"]["FlowDetail"];
export type VersionRead = components["schemas"]["VersionRead"];
export type RouteRead = components["schemas"]["RouteRead"];
export type LevelRead = components["schemas"]["LevelRead"];
export type ApproverType = components["schemas"]["LevelCreate"]["approver_type"];

export type RouteUpdate = components["schemas"]["RouteUpdate"];
export type LevelUpdate = components["schemas"]["LevelUpdate"];

/** `If-Match`: perubahan ditolak (409) bila baris sudah diubah pengguna lain. */
const ifMatch = (row: { version: number }) => ({ "If-Match": `"${row.version}"` });

export const APPROVER_TYPES: ApproverType[] = ["user", "role", "position", "supervisor"];

/** Field form yang bisa ditandai dari kode error `approval.*` (422, atau 409 untuk alur ganda). */
export const CODE_FIELD: Record<string, string> = {
  "approval.condition_invalid": "condition",
  "approval.condition_restricted": "condition",
  "approval.document_type_unknown": "document_type",
  "approval.flow_exists": "document_type",
  "approval.approver_type_unavailable": "approver_type",
};

export const isApiStatus = (e: unknown, s: number): boolean => e instanceof ApiError && e.status === s;

/** Klien tipis konfigurasi alur `/api/v1/approval`; non-2xx dilempar sebagai `ApiError`. */
export function createFlowsApi(client: ApiClient["client"]) {
  return {
    async list(page = 1, pageSize = 50): Promise<FlowPage> {
      const { data } = await client.GET("/api/v1/approval/flows", { params: { query: { page, page_size: pageSize } } });
      return data ?? { items: [], page, page_size: pageSize, has_more: false };
    },
    async detail(id: string): Promise<FlowDetail | null> {
      const { data } = await client.GET("/api/v1/approval/flows/{flow_id}", { params: { path: { flow_id: id } } });
      return data ?? null;
    },
    /** Jenis dokumen yang dikenal aplikasi dan boleh dilihat pengguna. */
    async documentTypes(): Promise<string[]> {
      const { data } = await client.GET("/api/v1/approval/document-types");
      return data!.items;
    },
    async createFlow(body: { document_type: string; name: string }): Promise<void> {
      await client.POST("/api/v1/approval/flows", { body });
    },
    async createDraft(flowId: string): Promise<void> {
      await client.POST("/api/v1/approval/flows/{flow_id}/versions", { params: { path: { flow_id: flowId } } });
    },
    async addRoute(versionId: string, body: { name: string; priority: number; condition: Record<string, unknown> | null }): Promise<void> {
      await client.POST("/api/v1/approval/versions/{version_id}/routes", { params: { path: { version_id: versionId } }, body });
    },
    async addLevel(
      routeId: string,
      body: { level_no: number; name: string; approver_type: ApproverType; membership_id?: string; role_id?: string; ref?: string },
    ): Promise<void> {
      await client.POST("/api/v1/approval/routes/{route_id}/levels", { params: { path: { route_id: routeId } }, body });
    },
    async updateRoute(route: RouteRead, body: RouteUpdate): Promise<void> {
      await client.PATCH("/api/v1/approval/routes/{route_id}", { params: { path: { route_id: route.id }, header: ifMatch(route) }, body });
    },
    async deleteRoute(route: RouteRead): Promise<void> {
      await client.DELETE("/api/v1/approval/routes/{route_id}", { params: { path: { route_id: route.id }, header: ifMatch(route) } });
    },
    async updateLevel(level: LevelRead, body: LevelUpdate): Promise<void> {
      await client.PATCH("/api/v1/approval/levels/{level_id}", { params: { path: { level_id: level.id }, header: ifMatch(level) }, body });
    },
    async deleteLevel(level: LevelRead): Promise<void> {
      await client.DELETE("/api/v1/approval/levels/{level_id}", { params: { path: { level_id: level.id }, header: ifMatch(level) } });
    },
    async publish(versionId: string): Promise<void> {
      await client.POST("/api/v1/approval/versions/{version_id}/publish", { params: { path: { version_id: versionId } } });
    },
  };
}
export type FlowsApi = ReturnType<typeof createFlowsApi>;
