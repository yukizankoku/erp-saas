/** Panel samping "Riwayat" (ADR 0019 §4): audit satu record, terbaru dulu. */
import { formatDateTime } from "@erp/i18n";
import { Button } from "@erp/ui";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { AUDIT_ACTIONS, changeRows, createAuditApi } from "../audit/api";
import type { AuditEvent, Shown } from "../audit/api";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { formatValue } from "./format";
import { labelText, readableFields, shortId } from "./meta";
import type { Can, FieldMeta, ModelMeta, Row } from "./meta";

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

/** `custom_fields` dipecah per field (`cf.<key>`) agar tampil dengan labelnya, bukan JSON mentah. */
function splitCustom(changes: AuditEvent["changes"]): AuditEvent["changes"] {
  const v = changes?.custom_fields;
  if (!changes || !isObj(v)) return changes;
  const rest = Object.fromEntries(Object.entries(changes).filter(([k]) => k !== "custom_fields"));
  if (!("new" in v)) return { ...rest, ...Object.fromEntries(Object.entries(v).map(([k, x]) => [`cf.${k}`, x])) };
  if (!isObj(v.new) || (v.old !== undefined && v.old !== null && !isObj(v.old))) return changes;
  const before = isObj(v.old) ? v.old : {};
  const after = v.new;
  for (const k of new Set([...Object.keys(before), ...Object.keys(after)])) {
    if (JSON.stringify(before[k]) !== JSON.stringify(after[k])) rest[`cf.${k}`] = { old: before[k] ?? null, new: after[k] ?? null };
  }
  return rest;
}

/** Kolom sistem: perusahaan sudah tampil di atas halaman, dan hapus/pulihkan sudah disebut aksinya. */
const HIDDEN = new Set(["company_id", "deleted_at", "deleted_by", "delete_batch_id"]);

/** Pengajuan tanpa alur yang cocok (ADR 0021 §8). */
const autoApproved = (i: AuditEvent) => i.action === "status_change" && i.changes?.approval === "not_required";

const fileDeleted = (i: AuditEvent) => i.changes?.attachment === "deleted";
/** Peristiwa yang judulnya sendiri sudah lengkap, tanpa rincian perubahan. */
const eventTitle = (i: AuditEvent) => (autoApproved(i) ? "records.approval.auto" : fileDeleted(i) ? "records.attachments.deleted" : null);

export function HistoryPanel({ model, can, entityType, id, row }: { model: ModelMeta; can: Can; entityType: string; id: string; row: Row }) {
  const { t, locale, timeZone } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createAuditApi(client), [client]);
  const titleId = useId();
  const [items, setItems] = useState<AuditEvent[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState<"forbidden" | "error" | null>(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const inflight = useRef(false);

  const load = useCallback(
    async (cursor?: string) => {
      inflight.current = true;
      setBusy(true);
      setError(null);
      try {
        const res = await api.history(entityType, id, cursor);
        if (!live.current) return;
        setItems((prev) => (cursor && prev ? [...prev, ...res.items] : res.items));
        setNext(res.next_cursor);
      } catch (e) {
        if (live.current) setError(isForbidden(e) ? "forbidden" : "error");
      } finally {
        inflight.current = false;
        if (live.current) setBusy(false);
      }
    },
    [api, entityType, id],
  );

  useEffect(() => {
    live.current = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
    return () => {
      live.current = false;
    };
  }, [load]);

  const fields = useMemo(() => new Map(readableFields(model, can).map((f) => [f.key, f])), [model, can]);
  const text = (f: FieldMeta | undefined, v: string) => {
    if (f?.type !== "reference") return f ? formatValue(f, v, t, locale, timeZone) : v;
    // Audit hanya mencatat id; labelnya diketahui bila rujukan itu masih terpasang.
    return row[f.key] === v && row[`${f.key}_label`] ? String(row[`${f.key}_label`]) : shortId(v);
  };
  const value = (f: FieldMeta | undefined, v: Shown) =>
    v.kind === "text" ? text(f, v.text) : <span className="text-muted">{t(v.kind === "redacted" ? "audit.redacted" : "audit.empty_value")}</span>;

  return (
    <aside aria-labelledby={titleId} aria-busy={busy} className="min-w-0 rounded-lg border border-border p-3">
      <h3 id={titleId} className="mb-2 font-semibold">{t("records.side.history")}</h3>
      {items === null && !error && <p role="status" className="text-muted">{t("page.loading")}</p>}
      {items?.length === 0 && <p role="status" className="text-muted">{t("records.history.empty")}</p>}
      {items && items.length > 0 && (
        <ol className="space-y-3">
          {items.map((i) => (
            <li key={i.id} className="border-b border-border pb-2 last:border-b-0">
              <p className="font-medium">{t(eventTitle(i) ?? (AUDIT_ACTIONS.includes(i.action) ? `audit.action.${i.action}` : i.action))}</p>
              <p className="text-muted">
                {i.actor_name ?? (i.actor_user_id ? i.actor_user_id.slice(0, 8) : t("audit.system"))}
                {" · "}
                <time dateTime={i.occurred_at}>{formatDateTime(i.occurred_at, timeZone, locale)}</time>
              </p>
              <ul>
                {/* Company tidak pernah berubah dan sudah terlihat di bilah atas. */}
                {changeRows(eventTitle(i) ? null : splitCustom(i.changes)).filter((r) => !HIDDEN.has(r.field)).map((r) => {
                  const f = fields.get(r.field);
                  return (
                    <li key={r.field} className="break-words">
                      {f ? labelText(f, t, locale) : r.field}: {r.diff && <>{r.old ? value(f, r.old) : "—"} → </>}
                      {value(f, r.new)}
                    </li>
                  );
                })}
              </ul>
            </li>
          ))}
        </ol>
      )}
      {error && <p role="alert" className="mt-2 text-danger">{t(error === "forbidden" ? "audit.forbidden" : "audit.error")}</p>}
      {/* Tombol tidak dilepas/disabled saat memuat agar fokus bertahan. */}
      {(next || (error === "error" && items === null)) && (
        <Button variant="secondary" className="mt-2" aria-disabled={busy || undefined}
          onClick={() => (inflight.current ? undefined : void load(next ?? undefined))}>
          {t(error ? "audit.retry" : "audit.load_more")}
        </Button>
      )}
    </aside>
  );
}
