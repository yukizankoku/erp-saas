/** Persetujuan satu record: arti status, tombol ajukan, dan riwayat aksinya (CORE-APV-05, ADR 0021 §8). */
import { ApiError } from "@erp/api-client";
import { formatDateTime } from "@erp/i18n";
import { Button } from "@erp/ui";
import { useEffect, useId, useMemo, useState } from "react";

import { createApprovalApi } from "../approval/api";
import type { ActionRead } from "../approval/api";
import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { ApiRecordSource } from "./api";
import type { RecordContext } from "./FormView";
import { allowedActions, shortId } from "./meta";
import type { ActionMeta, ModelMeta, StateMeta } from "./meta";

interface Props extends RecordContext {
  model: ModelMeta;
  companyId: string;
  act: ApiRecordSource["act"];
  /** Status berubah di server: daftar perlu dimuat ulang. */
  onChanged: () => void;
}

const labelOf = (states: StateMeta[], value: string) => states.find((s) => s.value === value)?.labelKey;

export function ApprovalPanel({ model, companyId, row, dirty, replace, refresh, act, onChanged }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const titleId = useId();
  const wf = model.workflow!;
  const id = String(row[model.idKey ?? "id"]);
  const status = String(row[wf.field] ?? "");
  const actions = allowedActions(model, status, () => true).filter((a) => a.endpoint); // izin sudah disaring server
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const run = async (action: ActionMeta) => {
    setBusy(true);
    setMessage(null);
    try {
      const next = await act(id, action.endpoint!, row.version);
      replace(next);
      onChanged();
      setMessage({ ok: true, text: t(next[wf.field] === "approved" ? "records.approval.auto" : "records.approval.sent") });
    } catch (e) {
      const stale = e instanceof ApiError && e.code === "record.version_conflict";
      if (stale) refresh();
      setMessage({ ok: false, text: stale ? t("records.approval.stale") : errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby={titleId} className="space-y-2 rounded-lg border border-border p-3">
      <h3 id={titleId} className="font-semibold">{t("records.approval.title")}</h3>
      {labelOf(wf.states, status) && <p className="text-muted">{t(`records.approval.hint.${status}`)}</p>}
      {message && <p role={message.ok ? "status" : "alert"} className={message.ok ? "text-success" : "text-danger"}>{message.text}</p>}
      {actions.length > 0 && dirty && <p className="text-muted">{t("records.approval.save_first")}</p>}
      {actions.map((a) => (
        <Button key={a.key} variant="secondary" disabled={busy || dirty} onClick={() => void run(a)}>{t(a.labelKey)}</Button>
      ))}
      {/* Versi baru = riwayat dimuat ulang. */}
      {model.panels?.includes("approval") && <Actions key={`${id}:${String(row.version)}`} documentType={model.key} id={id} companyId={companyId} />}
    </section>
  );
}

function Actions({ documentType, id, companyId }: { documentType: string; id: string; companyId: string }) {
  const { t, locale, timeZone } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createApprovalApi(client), [client]);
  const [items, setItems] = useState<ActionRead[]>([]);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    api.history(documentType, id, companyId).then(
      (found) => live && setItems(found),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [api, documentType, id, companyId]);
  if (failed) return <p role="alert" className="text-danger">{t("records.approval.history_error")}</p>;
  if (items.length === 0) return null;
  return (
    <ol aria-label={t("approvals.history.title")} className="space-y-1 border-t border-border pt-2">
      {items.map((a) => (
        <li key={a.id} className="break-words">
          <strong>{t(`approvals.action.${a.action}`)}</strong>
          {a.level_no ? ` (${t("approvals.level_short", { level: a.level_no })})` : ""}
          {" · "}{a.actor_name ?? shortId(a.actor_user_id)}{" · "}
          <time dateTime={a.created_at}>{formatDateTime(a.created_at, timeZone, locale)}</time>
          {a.comment && <p className="text-muted">{a.comment}</p>}
        </li>
      ))}
    </ol>
  );
}
