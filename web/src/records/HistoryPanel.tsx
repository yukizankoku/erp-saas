/** Panel samping "Riwayat" (ADR 0019 §4): audit satu record, terbaru dulu. */
import { formatDateTime } from "@erp/i18n";
import { Button } from "@erp/ui";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { AUDIT_ACTIONS, changeRows, createAuditApi } from "../audit/api";
import type { AuditEvent, Shown } from "../audit/api";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { labelText, readableFields } from "./meta";
import type { Can, ModelMeta } from "./meta";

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

export function HistoryPanel({ model, can, entityType, id }: { model: ModelMeta; can: Can; entityType: string; id: string }) {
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

  const labels = useMemo(
    () => new Map(readableFields(model, can).map((f) => [f.key, labelText(f, t, locale)])),
    [model, can, t, locale],
  );
  const value = (v: Shown) =>
    v.kind === "text" ? v.text : <span className="text-muted">{t(v.kind === "redacted" ? "audit.redacted" : "audit.empty_value")}</span>;

  return (
    <aside aria-labelledby={titleId} aria-busy={busy} className="min-w-0 self-start rounded-lg border border-border p-3">
      <h3 id={titleId} className="mb-2 font-semibold">{t("records.side.history")}</h3>
      {items === null && !error && <p role="status" className="text-muted">{t("page.loading")}</p>}
      {items?.length === 0 && <p role="status" className="text-muted">{t("records.history.empty")}</p>}
      {items && items.length > 0 && (
        <ol className="space-y-3">
          {items.map((i) => (
            <li key={i.id} className="border-b border-border pb-2 last:border-b-0">
              <p className="font-medium">{AUDIT_ACTIONS.includes(i.action) ? t(`audit.action.${i.action}`) : i.action}</p>
              <p className="text-muted">
                {i.actor_name ?? (i.actor_user_id ? i.actor_user_id.slice(0, 8) : t("audit.system"))}
                {" · "}
                <time dateTime={i.occurred_at}>{formatDateTime(i.occurred_at, timeZone, locale)}</time>
              </p>
              <ul>
                {changeRows(splitCustom(i.changes)).map((r) => (
                  <li key={r.field} className="break-words">
                    {labels.get(r.field) ?? r.field}: {r.diff && <>{r.old ? value(r.old) : "—"} → </>}
                    {value(r.new)}
                  </li>
                ))}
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
