import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

import { companyHeaders } from "../records/api";

export type InboxItem = components["schemas"]["InboxItem"];
export type InboxPage = components["schemas"]["InboxPage"];
export type PendingItem = components["schemas"]["PendingItem"];
export type PendingPage = components["schemas"]["PendingPage"];
export type RequestDetail = components["schemas"]["RequestDetail"];
export type ActionRead = components["schemas"]["ActionRead"];
export type ActionResult = components["schemas"]["ActionResult"];

/** Alasan reject/return: min. 3 karakter bersih (sama dengan service backend). */
export const MIN_REASON = 3;
export const isReasonValid = (v: string): boolean => v.trim().length >= MIN_REASON;

export const newIdempotencyKey = (): string => crypto.randomUUID();

/**
 * Klien tipis `/api/v1/approval` (inbox, detail, aksi); non-2xx dilempar sebagai `ApiError`.
 * Daftar mencakup semua perusahaan dalam cakupan pengguna, kecuali `companyId` diisi.
 */
export function createApprovalApi(client: ApiClient["client"]) {
  const path = (id: string) => ({ params: { path: { request_id: id } } });
  const keyed = (id: string, key: string) => ({ params: { path: { request_id: id }, header: { "Idempotency-Key": key } } });
  return {
    async inbox(page = 1, pageSize = 25, documentType?: string, companyId = ""): Promise<InboxPage> {
      const type = documentType?.trim();
      const { data } = await client.GET("/api/v1/approval/inbox", {
        params: { query: { page, page_size: pageSize, ...(type ? { document_type: type } : {}) } },
        headers: companyHeaders(companyId),
      });
      return data ?? { items: [], page, page_size: pageSize, has_more: false, truncated: false, can_manage: false };
    },
    /** Semua yang menunggu dalam cakupan pengguna (izin kelola alur). */
    async pending(page = 1, pageSize = 25, documentType?: string, companyId = ""): Promise<PendingPage> {
      const type = documentType?.trim();
      const { data } = await client.GET("/api/v1/approval/requests", {
        params: { query: { page, page_size: pageSize, ...(type ? { document_type: type } : {}) } },
        headers: companyHeaders(companyId),
      });
      return data!;
    },
    /** Aksi pada semua pengajuan satu dokumen, terlama dulu. */
    async history(documentType: string, documentId: string, companyId: string): Promise<ActionRead[]> {
      const { data } = await client.GET("/api/v1/approval/history", {
        params: { query: { document_type: documentType, document_id: documentId } },
        headers: companyHeaders(companyId),
      });
      return data!.actions;
    },
    async cancel(id: string, reason: string | null): Promise<void> {
      await client.POST("/api/v1/approval/requests/{request_id}/cancel", { ...path(id), body: { reason } });
    },
    async detail(id: string): Promise<RequestDetail | null> {
      const { data } = await client.GET("/api/v1/approval/requests/{request_id}", path(id));
      return data ?? null;
    },
    async approve(id: string, expectedLevel: number, comment: string | null, key: string): Promise<void> {
      await client.POST("/api/v1/approval/requests/{request_id}/approve", {
        ...keyed(id, key),
        body: { expected_level: expectedLevel, comment },
      });
    },
    async reject(id: string, expectedLevel: number, reason: string, key: string): Promise<void> {
      await client.POST("/api/v1/approval/requests/{request_id}/reject", {
        ...keyed(id, key),
        body: { expected_level: expectedLevel, reason },
      });
    },
    async returnForRevision(id: string, expectedLevel: number, reason: string, key: string): Promise<void> {
      await client.POST("/api/v1/approval/requests/{request_id}/return", {
        ...keyed(id, key),
        body: { expected_level: expectedLevel, reason },
      });
    },
    async comment(id: string, text: string): Promise<void> {
      await client.POST("/api/v1/approval/requests/{request_id}/comment", { ...path(id), body: { text } });
    },
  };
}
export type ApprovalApi = ReturnType<typeof createApprovalApi>;

export const isStatus = (e: unknown, s: number): boolean => e instanceof ApiError && e.status === s;
