import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

import { isForbidden } from "../auth/errors";

export type Role = components["schemas"]["RoleRead"];
export type RolePage = components["schemas"]["RolePage"];
export type RoleCreate = components["schemas"]["RoleCreate"];
export type RoleUpdate = components["schemas"]["RoleUpdate"];
export type PermissionMenu = components["schemas"]["PermissionMenu"];

const NIL_ID = "00000000-0000-0000-0000-000000000000";

/** Galat selain 403 izin berarti pemeriksaan izin di server sudah lolos. */
async function allowed(probe: () => Promise<unknown>): Promise<boolean> {
  try {
    await probe();
    return true;
  } catch (e) {
    if (isForbidden(e)) return false;
    if (e instanceof ApiError && (e.code === "plan.read_only" || [404, 422, 428].includes(e.status))) return true;
    throw e;
  }
}

/** Klien tipis role `/api/v1/iam`; non-2xx dilempar sebagai `ApiError`. */
export function createIamApi(client: ApiClient["client"]) {
  return {
    async permissions(): Promise<PermissionMenu[]> {
      const { data } = await client.GET("/api/v1/iam/permissions");
      return data!; // non-2xx sudah dilempar klien
    },
    async list(page: number, pageSize: number): Promise<RolePage> {
      const { data } = await client.GET("/api/v1/iam/roles", { params: { query: { page, page_size: pageSize } } });
      return data!;
    },
    async get(id: string): Promise<Role> {
      const { data } = await client.GET("/api/v1/iam/roles/{role_id}", { params: { path: { role_id: id } } });
      return data!;
    },
    async create(body: RoleCreate): Promise<Role> {
      const { data } = await client.POST("/api/v1/iam/roles", { body });
      return data!;
    },
    async update(role: Role, body: RoleUpdate): Promise<Role> {
      const { data } = await client.PATCH("/api/v1/iam/roles/{role_id}", {
        params: { path: { role_id: role.id }, header: { "If-Match": `"${role.version}"` } },
        body,
      });
      return data!;
    },
    /**
     * Web belum punya sumber izin per user (lihat `numbering/api.ts`). Uji izin memakai request yang
     * pasti ditolak validasi sehingga tidak menulis apa pun: server mengecek izin lebih dulu (403),
     * baru body kosong (422) atau `If-Match` yang tidak dikirim (428).
     */
    canCreate: (): Promise<boolean> => allowed(() => client.POST("/api/v1/iam/roles", { body: {} as RoleCreate })),
    canEdit: (): Promise<boolean> =>
      allowed(() =>
        client.PATCH("/api/v1/iam/roles/{role_id}", {
          params: { path: { role_id: NIL_ID }, header: {} as { "If-Match": string } },
          body: {},
        }),
      ),
  };
}
export type IamApi = ReturnType<typeof createIamApi>;
