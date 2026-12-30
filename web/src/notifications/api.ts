import { ApiError } from "@erp/api-client";
import type { ApiClient } from "@erp/api-client";

/**
 * Klien tipis `/api/v1/notifications` (kontrak PR #104, ADR-0017). Endpoint belum ada di OpenAPI
 * hasil generate, jadi dipanggil lewat client longgar; error non-2xx tetap dilempar sebagai `ApiError`.
 * Semua rute khusus user yang sedang masuk (tanpa parameter user / company).
 */
export interface NotificationItem {
  id: string;
  event_type: string;
  title: string;
  body: string;
  payload: Record<string, unknown>;
  link: string | null;
  read_at: string | null;
  created_at: string;
}
export interface NotificationPage {
  items: NotificationItem[];
  next_cursor: string | null;
}
export interface PreferenceItem {
  event_type: string;
  title: string;
  in_app: boolean;
  email: boolean;
}
export interface Preferences {
  items: PreferenceItem[];
  /** `false` = alamat belum terbukti: server tidak mengirim email notifikasi. */
  email_verified: boolean;
}
/** `start`/`end` "HH:MM[:SS]" waktu lokal `timezone`; keduanya null = tanpa jam tenang. */
export interface QuietHours {
  start: string | null;
  end: string | null;
  timezone: string;
}

interface LooseClient {
  GET(path: string, init?: { params?: { query?: Record<string, unknown> } }): Promise<{ data?: unknown }>;
  POST(path: string, init?: { body?: unknown }): Promise<{ data?: unknown }>;
  PUT(path: string, init?: { body?: unknown }): Promise<{ data?: unknown }>;
}

const BASE = "/api/v1/notifications";

export function createNotificationsApi(client: ApiClient["client"]) {
  const c = client as unknown as LooseClient;
  return {
    async list(opts: { limit?: number; cursor?: string | null; unreadOnly?: boolean } = {}): Promise<NotificationPage> {
      const query: Record<string, unknown> = { limit: opts.limit ?? 30 };
      if (opts.cursor) query.cursor = opts.cursor;
      if (opts.unreadOnly) query.unread_only = true;
      const { data } = await c.GET(BASE, { params: { query } });
      return (data as NotificationPage | undefined) ?? { items: [], next_cursor: null };
    },
    async unreadCount(): Promise<number> {
      const { data } = await c.GET(`${BASE}/unread-count`);
      return (data as { count: number } | undefined)?.count ?? 0;
    },
    async markRead(id: string): Promise<NotificationItem> {
      const { data } = await c.POST(`${BASE}/${encodeURIComponent(id)}/read`);
      return data as NotificationItem;
    },
    async markAllRead(): Promise<number> {
      const { data } = await c.POST(`${BASE}/read-all`);
      return (data as { updated: number } | undefined)?.updated ?? 0;
    },
    async getPreferences(): Promise<Preferences> {
      const { data } = await c.GET(`${BASE}/preferences`);
      return (data as Preferences | undefined) ?? { items: [], email_verified: true };
    },
    async putPreferences(items: Pick<PreferenceItem, "event_type" | "in_app" | "email">[]): Promise<PreferenceItem[]> {
      const { data } = await c.PUT(`${BASE}/preferences`, { body: { items } });
      return (data as { items: PreferenceItem[] } | undefined)?.items ?? [];
    },
    async getQuietHours(): Promise<QuietHours> {
      const { data } = await c.GET(`${BASE}/quiet-hours`);
      return (data as QuietHours | undefined) ?? { start: null, end: null, timezone: "Asia/Jakarta" };
    },
    async putQuietHours(q: QuietHours): Promise<QuietHours> {
      const { data } = await c.PUT(`${BASE}/quiet-hours`, { body: q });
      return (data as QuietHours | undefined) ?? q;
    },
  };
}
export type NotificationsApi = ReturnType<typeof createNotificationsApi>;

/** 404 (backend belum terpasang) atau 403 (tanpa izin `core.notifications.view`): fitur dimatikan senyap. */
export const isUnavailable = (e: unknown): boolean => e instanceof ApiError && (e.status === 404 || e.status === 403);

/** Hanya path internal relatif; URL absolut, `//host`, `javascript:` dsb. → null (tidak dirender sebagai tautan). */
export function safeLink(raw: string | null | undefined): string | null {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) return null;
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(raw)) return null;
  try {
    const u = new URL(raw, window.location.origin);
    if (u.origin !== window.location.origin) return null;
    const out = u.pathname + u.search + u.hash;
    return out.startsWith("/") && !out.startsWith("//") ? out : null;
  } catch {
    return null;
  }
}

/** Sinyal antar-komponen: daftar/halaman mengubah status baca → lonceng menyegarkan badge. */
export const NOTIFICATIONS_CHANGED = "erp:notifications-changed";
export const emitNotificationsChanged = (): void => {
  window.dispatchEvent(new Event(NOTIFICATIONS_CHANGED));
};
