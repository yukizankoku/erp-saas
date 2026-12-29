import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

import { isForbidden } from "../auth/errors";

export type Role = components["schemas"]["RoleRead"];
export type RolePage = components["schemas"]["RolePage"];
export type RoleCreate = components["schemas"]["RoleCreate"];
export type RoleUpdate = components["schemas"]["RoleUpdate"];
export type PermissionMenu = components["schemas"]["PermissionMenu"];
export type Member = components["schemas"]["MemberRead"];
export type MemberListItem = components["schemas"]["MemberListItem"];
export type MemberPage = components["schemas"]["MemberPage"];
export type MemberScope = components["schemas"]["MemberScope"];
export type MemberStatus = "active" | "inactive";
export type Invitation = components["schemas"]["InvitationRead"];
export type InvitationPage = components["schemas"]["InvitationPage"];
export type InvitationCreate = components["schemas"]["InvitationCreate"];
export type InvitationLink = components["schemas"]["InvitationLink"];
/** `readOnly`: paket baca-saja, hanya menonaktifkan anggota yang masih boleh (ADR 0020 §6). */
export interface MemberAccess {
  edit: boolean;
  readOnly: boolean;
}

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

const versioned = (m: Member) => ({ path: { membership_id: m.id }, header: { "If-Match": `"${m.version}"` } });

/** Klien tipis role & anggota `/api/v1/iam`; non-2xx dilempar sebagai `ApiError`. */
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
    async remove(role: Role): Promise<void> {
      await client.DELETE("/api/v1/iam/roles/{role_id}", {
        params: { path: { role_id: role.id }, header: { "If-Match": `"${role.version}"` } },
      });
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
    canDelete: (): Promise<boolean> =>
      allowed(() =>
        client.DELETE("/api/v1/iam/roles/{role_id}", {
          params: { path: { role_id: NIL_ID }, header: {} as { "If-Match": string } },
        }),
      ),
    /** Semua role (untuk form penugasan), maks 20 halaman × 200. */
    async allRoles(): Promise<Role[]> {
      const all: Role[] = [];
      for (let p = 1; p <= 20; p++) {
        const res = await this.list(p, 200);
        all.push(...res.items);
        if (!res.has_more) break;
      }
      return all;
    },
    async members(page: number, pageSize: number, filter: { q: string; status: MemberStatus | "" }): Promise<MemberPage> {
      const q = filter.q.trim();
      const { data } = await client.GET("/api/v1/iam/members", {
        params: { query: { page, page_size: pageSize, ...(q ? { q } : {}), ...(filter.status ? { status: filter.status } : {}) } },
      });
      return data!;
    },
    async member(id: string): Promise<Member> {
      const { data } = await client.GET("/api/v1/iam/members/{membership_id}", { params: { path: { membership_id: id } } });
      return data!;
    },
    async setMemberRoles(member: Member, roleIds: string[]): Promise<Member> {
      const { data } = await client.PUT("/api/v1/iam/members/{membership_id}/roles", { params: versioned(member), body: { role_ids: roleIds } });
      return data!;
    },
    async setMemberScopes(member: Member, scopeAll: boolean, scopes: MemberScope[]): Promise<Member> {
      const { data } = await client.PUT("/api/v1/iam/members/{membership_id}/scopes", {
        params: versioned(member),
        body: { scope_all: scopeAll, scopes: scopeAll ? [] : scopes },
      });
      return data!;
    },
    async photo(id: string): Promise<Blob> {
      const { data } = await client.GET("/api/v1/iam/members/{membership_id}/photo", { params: { path: { membership_id: id } }, parseAs: "blob" });
      return data as Blob;
    },
    async suspend(id: string): Promise<void> {
      await client.POST("/api/v1/iam/members/{membership_id}/suspend", { params: { path: { membership_id: id } } });
    },
    async reactivate(id: string): Promise<void> {
      await client.POST("/api/v1/iam/members/{membership_id}/reactivate", { params: { path: { membership_id: id } } });
    },
    async invitations(page: number, pageSize: number): Promise<InvitationPage> {
      const { data } = await client.GET("/api/v1/iam/invitations", { params: { query: { page, page_size: pageSize } } });
      return data!;
    },
    /** Uji izin seperti `canCreate`; `null` = boleh, tetapi paket sedang baca-saja. */
    async canInvite(): Promise<boolean | null> {
      try {
        await client.POST("/api/v1/iam/invitations", { body: {} as InvitationCreate });
      } catch (e) {
        if (e instanceof ApiError && e.code === "plan.read_only") return null;
        if (e instanceof ApiError && e.status === 422) return true;
        if (isForbidden(e)) return false;
        throw e;
      }
      return true;
    },
    async invite(body: InvitationCreate): Promise<Invitation> {
      const { data } = await client.POST("/api/v1/iam/invitations", { body });
      return data!;
    },
    async resendInvitation(id: string): Promise<Invitation> {
      const { data } = await client.POST("/api/v1/iam/invitations/{invitation_id}/resend", { params: { path: { invitation_id: id } } });
      return data!;
    },
    async invitationLink(id: string): Promise<InvitationLink> {
      const { data } = await client.POST("/api/v1/iam/invitations/{invitation_id}/link", { params: { path: { invitation_id: id } } });
      return data!;
    },
    async revokeInvitation(id: string): Promise<void> {
      await client.DELETE("/api/v1/iam/invitations/{invitation_id}", { params: { path: { invitation_id: id } } });
    },
    /** Uji izin seperti `canEdit` (tanpa `If-Match` = tidak menulis); izin dicek server sebelum status paket. */
    async memberAccess(): Promise<MemberAccess> {
      let readOnly = false;
      const edit = await allowed(async () => {
        try {
          await client.PUT("/api/v1/iam/members/{membership_id}/roles", {
            params: { path: { membership_id: NIL_ID }, header: {} as { "If-Match": string } },
            body: { role_ids: [] },
          });
        } catch (e) {
          readOnly = e instanceof ApiError && e.code === "plan.read_only";
          throw e;
        }
      });
      return { edit, readOnly };
    },
  };
}
export type IamApi = ReturnType<typeof createIamApi>;
