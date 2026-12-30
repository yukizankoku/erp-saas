import type { ApiClient, components } from "@erp/api-client";
import { catalogs } from "@erp/i18n";

export type AuditEvent = components["schemas"]["AuditEventRead"];
export type AuditPage = components["schemas"]["AuditPageRead"];

export interface AuditQuery {
  action?: string;
  entityType?: string;
  companyId?: string;
  /** Instan ISO; `from` inklusif, `to` eksklusif. */
  from?: string;
  to?: string;
  cursor?: string;
  limit?: number;
}

const ENTITY = "audit.entity.";
/** Jenis data yang punya nama terjemahan; generator modul menambahkan kuncinya untuk modul baru. */
export const namedEntities = (): string[] => Object.keys(catalogs.id).filter((k) => k.startsWith(ENTITY)).map((k) => k.slice(ENTITY.length));
/** Nama jenis data dari nama tabelnya; yang belum dikenal tampil apa adanya. */
export const entityName = (entity: string, t: (key: string) => string): string =>
  Object.hasOwn(catalogs.id, ENTITY + entity) ? t(ENTITY + entity) : entity;

/** Aksi audit yang punya nama terjemahan (`audit.action.*`). */
export const AUDIT_ACTIONS = [
  "create", "update", "delete", "restore", "purge", "status_change", "approve", "reject", "print", "export", "import",
  "login", "logout", "login_failed", "plan_change",
];

/** Klien tipis `/api/v1/audit` (read-only); non-2xx dilempar sebagai `ApiError`. */
export function createAuditApi(client: ApiClient["client"]) {
  return {
    async events(q: AuditQuery): Promise<AuditPage> {
      const { data } = await client.GET("/api/v1/audit/events", {
        params: {
          query: {
            action: q.action ? [q.action] : undefined,
            entity_type: q.entityType || undefined,
            company_id: q.companyId || undefined,
            date_from: q.from,
            date_to: q.to,
            cursor: q.cursor,
            limit: q.limit,
          },
        },
      });
      return data ?? { items: [], next_cursor: null };
    },
    async history(entityType: string, id: string, cursor?: string): Promise<AuditPage> {
      const { data } = await client.GET("/api/v1/audit/records/{entity_type}/{entity_id}", {
        params: { path: { entity_type: entityType, entity_id: id }, query: { cursor, limit: 20 } },
      });
      return data ?? { items: [], next_cursor: null };
    },
  };
}

const REDACTED = "[redacted]";
export type Shown = { kind: "text"; text: string } | { kind: "redacted" } | { kind: "empty" };
export interface ChangeRow {
  field: string;
  /** `false` = snapshot (buat/hapus): hanya ada satu nilai. */
  diff: boolean;
  /** `undefined` pada perubahan = nilai lama tidak tercatat (bukan kosong). */
  old?: Shown;
  new: Shown;
}

/** Redaksi di dalam objek (mis. `custom_fields`). */
const mask = (_: string, v: unknown): unknown => (v === REDACTED ? "•••" : v);

function shown(v: unknown): Shown {
  if (v === null || v === undefined || v === "") return { kind: "empty" };
  if (v === REDACTED) return { kind: "redacted" };
  return { kind: "text", text: typeof v === "object" ? JSON.stringify(v, mask) : String(v) };
}

const isDiff = (v: unknown): v is { old?: unknown; new?: unknown } =>
  typeof v === "object" && v !== null && !Array.isArray(v) && "new" in v && Object.keys(v).every((k) => k === "old" || k === "new");

/** `changes` audit → baris tampilan. Perubahan = `{field: {old, new}}`; buat/hapus = `{field: nilai}`. */
export function changeRows(changes: AuditEvent["changes"]): ChangeRow[] {
  return Object.entries(changes ?? {}).map(([field, v]) =>
    isDiff(v)
      ? { field, diff: true, ...("old" in v ? { old: shown(v.old) } : {}), new: shown(v.new) }
      : { field, diff: false, new: shown(v) },
  );
}
