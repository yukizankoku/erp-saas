import { ApiError } from "@erp/api-client";
import { formatDateTime } from "@erp/i18n";
import { Badge, Button, Dialog, DialogClose, DialogContent, Input, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";

import { ConditionEditor } from "../approval/ConditionEditor";
import { ApproverChoicesProvider, approverLabel, useApproverChoices } from "../approval/approvers";
import { ConditionChoicesProvider, useConditionChoices } from "../approval/choices";
import { describe, draftOf, emptyDraft, parseCondition, parseText, serialize, validate } from "../approval/condition";
import type { RowErrors } from "../approval/condition";
import { documentTypeName } from "../approval/documentType";
import { APPROVER_TYPES, CODE_FIELD, createFlowsApi, isApiStatus } from "../approval/flowsApi";
import type { ApproverType, FlowDetail, Flow, FlowsApi, LevelRead, LevelUpdate, RouteRead, RouteUpdate, VersionRead } from "../approval/flowsApi";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { Lookup } from "../records/Lookup";
import { useRouter } from "../router";

type Errors = Record<string, string>;

/**
 * Penanganan kirim form: guard useRef (anti klik ganda), 403 -> `onForbidden`, 422 -> galat per field
 * (loc terakhir atau kode `approval.*`), selain itu pesan di atas form. Teks `msg` server tidak ditampilkan.
 * 409 -> `onStale`: data di layar sudah tertinggal.
 */
function useSubmitter(fields: string[], onForbidden: () => void, t: (k: string) => string, onStale?: () => void) {
  const errorMessage = useErrorMessage();
  const guard = useRef(false);
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const run = async (action: () => Promise<void>): Promise<boolean> => {
    if (guard.current) return false;
    guard.current = true;
    setBusy(true);
    setFormError(null);
    try {
      await action();
      setErrors({});
      return true;
    } catch (err) {
      if (isForbidden(err)) {
        onForbidden();
        setFormError(t("approval_flows.forbidden_write"));
      } else if (err instanceof ApiError && (err.status === 422 || (err.code && CODE_FIELD[err.code]))) {
        const byField: Errors = {};
        for (const fe of err.fieldErrors) {
          const k = fe.loc[fe.loc.length - 1] ?? "";
          if (fields.includes(k)) byField[k] = t("approval_flows.err.invalid_field");
        }
        const coded = err.code ? CODE_FIELD[err.code] : undefined;
        if (coded && fields.includes(coded)) byField[coded] = errorMessage(err);
        setErrors(byField);
        if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
      } else {
        setFormError(errorMessage(err));
        if (isApiStatus(err, 409)) onStale?.();
      }
      return false;
    } finally {
      guard.current = false;
      setBusy(false);
    }
  };
  return { busy, errors, setErrors, formError, setFormError, run };
}

function Field({ id, label, error, children }: { id: string; label: string; error?: string; children: (p: object) => ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id}>{label}</label>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": error ? `${id}-err` : undefined })}
      {error ? (
        <span id={`${id}-err`} className="text-danger">
          {error}
        </span>
      ) : null}
    </div>
  );
}

const FormError = ({ msg }: { msg: string | null }) =>
  msg ? (
    <p role="alert" className="text-danger">
      {msg}
    </p>
  ) : null;

export default function ApprovalFlows() {
  return (
    <ConditionChoicesProvider>
      <ApproverChoicesProvider>
        <ApprovalFlowsPage />
      </ApproverChoicesProvider>
    </ConditionChoicesProvider>
  );
}

function ApprovalFlowsPage() {
  const { t, locale, timeZone } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createFlowsApi(client), [client]);
  const { search, navigate } = useRouter();
  const selectedId = new URLSearchParams(search).get("id");

  const [items, setItems] = useState<Flow[] | null>(null);
  const [listState, setListState] = useState<"ok" | "forbidden" | "error">("ok");
  const [detail, setDetail] = useState<FlowDetail | null>(null);
  const [detailState, setDetailState] = useState<"loading" | "ok" | "forbidden" | "error">("loading");
  const [canWrite, setCanWrite] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [pendingPublish, setPendingPublish] = useState<VersionRead | null>(null);
  const [publishError, setPublishError] = useState<string | null>(null);
  const publishGuard = useRef(false);
  const [publishing, setPublishing] = useState(false);

  const loadList = useCallback(async () => {
    try {
      const res = await api.list(1, 100);
      setItems(res.items);
      setListState("ok");
    } catch (e) {
      setListState(isForbidden(e) ? "forbidden" : "error");
      setItems((p) => p ?? []);
    }
  }, [api]);

  const loadDetail = useCallback(
    async (id: string) => {
      try {
        const d = await api.detail(id);
        setDetail(d);
        setDetailState(d ? "ok" : "error");
      } catch (e) {
        setDetail(null);
        setDetailState(isForbidden(e) ? "forbidden" : "error");
      }
    },
    [api],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadList();
  }, [loadList]);
  useEffect(() => {
    if (!selectedId) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setDetailState("loading");
    void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  const forbid = useCallback(() => setCanWrite(false), []);
  const refresh = async (msgKey: string) => {
    setNotice(t(msgKey));
    await Promise.all([loadList(), selectedId ? loadDetail(selectedId) : Promise.resolve()]);
  };

  const confirmPublish = async () => {
    const v = pendingPublish;
    if (!v || publishGuard.current) return;
    publishGuard.current = true;
    setPublishing(true);
    setPublishError(null);
    try {
      await api.publish(v.id);
      setPendingPublish(null);
      await refresh("approval_flows.done.publish");
    } catch (e) {
      if (isForbidden(e)) {
        setCanWrite(false);
        setPendingPublish(null);
        setPublishError(t("approval_flows.forbidden_write"));
      } else {
        setPublishError(errorMessage(e));
        if (isApiStatus(e, 409) && selectedId) {
          setPendingPublish(null);
          await loadDetail(selectedId);
        }
      }
    } finally {
      publishGuard.current = false;
      setPublishing(false);
    }
  };

  const typeName = (ty: string): string => (APPROVER_TYPES.includes(ty as ApproverType) ? t(`approval_flows.type.${ty}`) : ty);
  const statusName = (s: string): string => (s === "draft" || s === "published" ? t(`approval_flows.status.${s}`) : s);
  const publishedNo = (f: FlowDetail | null) =>
    f?.versions.filter((v) => v.status === "published").reduce((m, v) => Math.max(m, v.version_no), 0) || null;

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("approval_flows.title")}</h1>
      <p className="text-muted">{t("approval_flows.intro")}</p>
      {notice ? (
        <p role="status" className="my-2 text-success">
          {notice}
        </p>
      ) : null}
      {!canWrite ? (
        <p role="alert" className="my-2 text-danger">
          {t("approval_flows.forbidden_write")}
        </p>
      ) : null}
      <FormError msg={publishError} />

      {listState === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("approval_flows.forbidden")}
        </p>
      ) : (
        <>
          {listState === "error" ? (
            <div role="alert" className="mb-2 flex items-center gap-2 text-danger">
              {t("approval_flows.error")}
              <Button variant="secondary" onClick={() => void loadList()}>
                {t("approval_flows.retry")}
              </Button>
            </div>
          ) : null}
          {items === null ? (
            <p role="status" className="text-muted">
              {t("page.loading")}
            </p>
          ) : items.length === 0 ? (
            listState === "ok" ? <p className="text-muted">{t("approval_flows.empty")}</p> : null
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>{t("approval_flows.col.document_type")}</Th>
                  <Th>{t("approval_flows.col.name")}</Th>
                  <Th>{t("approval_flows.col.active")}</Th>
                  <Th>{t("approval_flows.col.open")}</Th>
                </tr>
              </thead>
              <tbody>
                {items.map((f) => (
                  <tr key={f.id}>
                    <Td>{documentTypeName(t, f.document_type)}</Td>
                    <Td>{f.name}</Td>
                    <Td>
                      <Badge tone={f.is_active ? "success" : "warning"}>{f.is_active ? t("common.yes") : t("common.no")}</Badge>
                    </Td>
                    <Td>
                      <Button variant="secondary" aria-label={t("approval_flows.open_for", { name: f.name })} onClick={() => navigate(`/settings/approval-flows?id=${f.id}`)}>
                        {t("approval_flows.open")}
                      </Button>
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
          {canWrite ? <CreateFlowForm api={api} onForbidden={forbid} onDone={() => void refresh("approval_flows.done.create_flow")} /> : null}
        </>
      )}

      {selectedId ? (
        <section className="mt-8" aria-labelledby="flow-detail-title">
          <h2 id="flow-detail-title" className="text-lg font-semibold">
            {t("approval_flows.detail.title")}
          </h2>
          {detailState === "loading" ? (
            <p role="status" className="text-muted">
              {t("page.loading")}
            </p>
          ) : detailState === "forbidden" ? (
            <p role="alert" className="text-danger">
              {t("approval_flows.forbidden")}
            </p>
          ) : detailState === "error" || !detail ? (
            <p role="alert" className="text-danger">
              {t("approval_flows.detail.error")}
            </p>
          ) : (
            <div className="flex flex-col gap-4">
              <p>
                <strong>{detail.name}</strong> ({documentTypeName(t, detail.document_type)}) — {t("approval_flows.published_version")}:{" "}
                {publishedNo(detail) ?? t("approval_flows.none")}
              </p>
              <p className="text-muted">{t("approval_flows.immutable_note")}</p>
              {canWrite ? (
                <div>
                  <DraftButton api={api} flowId={detail.id} hasDraft={detail.versions.some((v) => v.status === "draft")} onForbidden={forbid} onDone={() => void refresh("approval_flows.done.draft")} />
                </div>
              ) : null}
              {detail.versions.length === 0 ? <p className="text-muted">{t("approval_flows.versions.empty")}</p> : null}
              {[...detail.versions]
                .sort((a, b) => b.version_no - a.version_no)
                .map((v) => (
                  <VersionCard
                    key={v.id}
                    v={v}
                    canWrite={canWrite}
                    api={api}
                    statusName={statusName}
                    typeName={typeName}
                    when={(iso) => formatDateTime(iso, timeZone, locale)}
                    onForbidden={forbid}
                    onChanged={(k) => void refresh(k)}
                    onStale={() => void loadDetail(v.flow_id)}
                    onPublish={() => {
                      setPublishError(null);
                      setPendingPublish(v);
                    }}
                  />
                ))}
            </div>
          )}
        </section>
      ) : null}

      <Dialog
        open={pendingPublish !== null}
        onOpenChange={(o) => {
          if (!o && !publishing) setPendingPublish(null);
        }}
      >
        {pendingPublish ? (
          <DialogContent title={t("approval_flows.publish.title")} description={t("approval_flows.publish.body", { no: pendingPublish.version_no })}>
            <div className="flex justify-end gap-2 p-4">
              {publishError ? (
                <p role="alert" className="mr-auto text-danger">
                  {publishError}
                </p>
              ) : null}
              <DialogClose asChild>
                <Button>{t("common.cancel")}</Button>
              </DialogClose>
              <Button disabled={publishing} onClick={() => void confirmPublish()}>
                {t("approval_flows.publish.confirm")}
              </Button>
            </div>
          </DialogContent>
        ) : null}
      </Dialog>
    </div>
  );
}

function CreateFlowForm({ api, onForbidden, onDone }: { api: FlowsApi; onForbidden: () => void; onDone: () => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState({ document_type: "", name: "" });
  const s = useSubmitter(["document_type", "name"], onForbidden, t);
  const [types, setTypes] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    api.documentTypes().then((d) => live && setTypes(d), () => undefined); // gagal: ketik kodenya
    return () => {
      live = false;
    };
  }, [api]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const next: Errors = {};
    if (!form.document_type.trim()) next.document_type = t("approval_flows.err.required");
    if (!form.name.trim()) next.name = t("approval_flows.err.required");
    s.setErrors(next);
    if (Object.keys(next).length > 0) return;
    const ok = await s.run(() => api.createFlow({ document_type: form.document_type.trim(), name: form.name.trim() }));
    if (ok) {
      setForm({ document_type: "", name: "" });
      onDone();
    }
  };
  return (
    <form className="mt-6 flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="flow-form-title">
      <h2 id="flow-form-title" className="text-lg font-semibold">
        {t("approval_flows.create.title")}
      </h2>
      <Field id="flow-document_type" label={t("approval_flows.create.document_type")} error={s.errors.document_type}>
        {(p) =>
          types.length > 0 ? (
            <Select {...p} value={form.document_type} onChange={(e) => setForm((f) => ({ ...f, document_type: e.target.value }))}>
              <option value="">{t("approval_flows.create.pick_type")}</option>
              {types.map((d) => <option key={d} value={d}>{documentTypeName(t, d)}</option>)}
            </Select>
          ) : (
            <Input {...p} autoComplete="off" value={form.document_type} onChange={(e) => setForm((f) => ({ ...f, document_type: e.target.value }))} />
          )
        }
      </Field>
      <Field id="flow-name" label={t("approval_flows.create.name")} error={s.errors.name}>
        {(p) => <Input {...p} autoComplete="off" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />}
      </Field>
      <FormError msg={s.formError} />
      <div>
        <Button type="submit" disabled={s.busy}>
          {t("approval_flows.create.submit")}
        </Button>
      </div>
    </form>
  );
}

function DraftButton({ api, flowId, hasDraft, onForbidden, onDone }: { api: FlowsApi; flowId: string; hasDraft: boolean; onForbidden: () => void; onDone: () => void }) {
  const { t } = useI18n();
  const s = useSubmitter([], onForbidden, t);
  return (
    <>
      <Button
        variant="secondary"
        disabled={s.busy}
        onClick={() =>
          void s.run(() => api.createDraft(flowId)).then((ok) => {
            if (ok) onDone();
          })
        }
      >
        {hasDraft ? t("approval_flows.draft.open") : t("approval_flows.draft.create")}
      </Button>
      <FormError msg={s.formError} />
    </>
  );
}

function VersionCard(p: {
  v: VersionRead;
  canWrite: boolean;
  api: FlowsApi;
  statusName: (s: string) => string;
  typeName: (s: string) => string;
  when: (iso: string) => string;
  onForbidden: () => void;
  onChanged: (msgKey: string) => void;
  onStale: () => void;
  onPublish: () => void;
}) {
  const { t } = useI18n();
  const { v } = p;
  const [change, setChange] = useState<Change | null>(null);
  const isDraft = v.status === "draft";
  const editable = isDraft && p.canWrite;
  return (
    <article className="rounded border p-3" aria-labelledby={`ver-${v.id}`}>
      <h3 id={`ver-${v.id}`} className="flex items-center gap-2 font-semibold">
        {t("approval_flows.version_no", { no: v.version_no })}
        <Badge tone={isDraft ? "info" : "success"}>{p.statusName(v.status)}</Badge>
        {v.published_at ? <span className="font-normal text-muted">{p.when(v.published_at)}</span> : null}
      </h3>
      {!isDraft ? <p className="text-muted">{t("approval_flows.readonly")}</p> : null}
      {v.routes.length === 0 ? <p className="text-muted">{t("approval_flows.routes.empty")}</p> : null}
      {v.routes.map((r) => (
        <RouteBlock key={r.id} r={r} typeName={p.typeName} onChange={editable ? setChange : undefined} />
      ))}
      {editable ? (
        <div className="mt-3 flex flex-col gap-4">
          <RouteForm api={p.api} versionId={v.id} onForbidden={p.onForbidden} onDone={() => p.onChanged("approval_flows.done.route")} />
          {v.routes.length > 0 ? <LevelForm api={p.api} versionId={v.id} routes={v.routes} onForbidden={p.onForbidden} onDone={() => p.onChanged("approval_flows.done.level")} /> : null}
          <div>
            <Button onClick={p.onPublish}>{t("approval_flows.publish.button", { no: v.version_no })}</Button>
          </div>
        </div>
      ) : null}
      {editable && change ? (
        <ChangeDialog
          change={change}
          routes={v.routes}
          api={p.api}
          onForbidden={p.onForbidden}
          onStale={p.onStale}
          onClose={() => setChange(null)}
          onDone={(k) => {
            setChange(null);
            p.onChanged(k);
          }}
        />
      ) : null}
    </article>
  );
}

/** Ubah atau hapus satu route, atau satu jenjang di `route`, pada versi draf. */
type Change = { action: "edit" | "delete"; route: RouteRead; level?: LevelRead };

function ChangeDialog(p: {
  change: Change;
  routes: RouteRead[];
  api: FlowsApi;
  onForbidden: () => void;
  onStale: () => void;
  onClose: () => void;
  onDone: (msgKey: string) => void;
}) {
  const { t } = useI18n();
  const { action, route, level } = p.change;
  const s = useSubmitter([], p.onForbidden, t, p.onStale);
  const kind = level ? "level" : "route";
  const done = () => p.onDone(`approval_flows.done.${kind}_${action}`);
  const form = { api: p.api, versionId: `edit-${(level ?? route).id}`, onForbidden: p.onForbidden, onStale: p.onStale, onDone: done };
  const remove = async () => {
    if (await s.run(() => (level ? p.api.deleteLevel(level) : p.api.deleteRoute(route)))) done();
  };
  return (
    <Dialog
      open
      onOpenChange={(o) => {
        if (!o && !s.busy) p.onClose();
      }}
    >
      <DialogContent
        title={t(`approval_flows.${kind}.${action}`)}
        description={action === "delete" ? t(`approval_flows.${kind}.delete_body`, { name: (level ?? route).name }) : undefined}
        className="flex max-h-[85vh] flex-col"
      >
        {action === "delete" ? (
          <div className="flex flex-wrap justify-end gap-2 p-4">
            <FormError msg={s.formError} />
            <Button disabled={s.busy} onClick={p.onClose}>
              {t("common.cancel")}
            </Button>
            <Button variant="danger" disabled={s.busy} onClick={() => void remove()}>
              {t(`approval_flows.${kind}.delete`)}
            </Button>
          </div>
        ) : (
          <div className="min-h-0 overflow-y-auto p-4">
            {level ? <LevelForm {...form} routes={p.routes} level={level} /> : <RouteForm {...form} route={route} />}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

function RowActions({ kind, name, onPick }: { kind: "route" | "level"; name: string; onPick: (action: Change["action"]) => void }) {
  const { t } = useI18n();
  return (
    <span className="inline-flex gap-2">
      {(["edit", "delete"] as const).map((action) => (
        <Button key={action} variant="secondary" aria-label={t(`approval_flows.${kind}.${action}_for`, { name })} onClick={() => onPick(action)}>
          {t(`approval_flows.${action}`)}
        </Button>
      ))}
    </span>
  );
}

function RouteBlock({ r, typeName, onChange }: { r: RouteRead; typeName: (s: string) => string; onChange?: (change: Change) => void }) {
  const { t, locale } = useI18n();
  const { names } = useConditionChoices();
  const model = r.condition === null ? null : parseCondition(r.condition);
  const levels = [...r.levels].sort((a, b) => a.level_no - b.level_no);
  const { nameOf } = useApproverChoices();
  return (
    <div className="mt-3">
      <div className="flex flex-wrap items-center gap-3">
        <h4 className="font-medium">
          {r.name} <span className="text-muted">({t("approval_flows.priority_n", { n: r.priority })})</span>
        </h4>
        {onChange ? <RowActions kind="route" name={r.name} onPick={(action) => onChange({ action, route: r })} /> : null}
      </div>
      <p className="break-words text-muted">
        {t("approval_flows.condition")}:{" "}
        {r.condition_hidden
          ? t("approval_flows.condition.hidden")
          : r.condition === null
            ? t("approval_flows.condition.default")
            : model
              ? describe(model, t, locale, names)
              : <code className="break-all">{JSON.stringify(r.condition)}</code>}
      </p>
      {levels.length === 0 ? (
        <p className="text-muted">{t("approval_flows.levels.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("approval_flows.col.level_no")}</Th>
              <Th>{t("approval_flows.col.level_name")}</Th>
              <Th>{t("approval_flows.col.approver_type")}</Th>
              <Th>{t("approval_flows.col.approver_value")}</Th>
              {onChange ? <Th>{t("approval_flows.col.actions")}</Th> : null}
            </tr>
          </thead>
          <tbody>
            {levels.map((l) => (
              <tr key={l.id}>
                <Td>{l.level_no}</Td>
                <Td>{l.name}</Td>
                <Td>{typeName(l.approver_type)}</Td>
                <Td>{approverLabel(l, nameOf)}</Td>
                {onChange ? (
                  <Td>
                    <RowActions kind="level" name={l.name} onPick={(action) => onChange({ action, route: r, level: l })} />
                  </Td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </div>
  );
}

interface FormProps {
  api: FlowsApi;
  /** Awalan id unik; saat menambah juga versi tujuannya. */
  versionId: string;
  onForbidden: () => void;
  onStale?: () => void;
  onDone: () => void;
}

/** Tambah route, atau ubah `route` bila diberikan. */
function RouteForm({ api, versionId, route, onForbidden, onStale, onDone }: FormProps & { route?: RouteRead }) {
  const { t } = useI18n();
  const [form, setForm] = useState({ name: route?.name ?? "", priority: String(route?.priority ?? 0) });
  const [draft, setDraft] = useState(() => (route ? draftOf(route.condition) : emptyDraft()));
  // Kondisi yang tidak disentuh tidak dikirim, jadi isinya tidak mungkin berubah tanpa sengaja.
  const [conditionChanged, setConditionChanged] = useState(!route);
  const [rowErrors, setRowErrors] = useState<RowErrors>({});
  const s = useSubmitter(["name", "priority", "condition"], onForbidden, t, onStale);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const next: Errors = {};
    if (!form.name.trim()) next.name = t("approval_flows.err.required");
    const prio = Number(form.priority);
    if (form.priority.trim() === "" || !Number.isInteger(prio) || prio < 0 || prio > 10000) next.priority = t("approval_flows.err.priority");
    let condition: Record<string, unknown> | null = null;
    let invalidRows: RowErrors = {};
    if (!conditionChanged) {
      // dilewati
    } else if (draft.mode === "json") {
      const parsed = parseText(draft.text);
      if (parsed.ok) condition = parsed.value;
      else next.condition = t(parsed.reason === "json" ? "approval_flows.err.condition_json" : "approval_flows.cond.switch.number");
    } else {
      invalidRows = validate(draft.model);
      if (Object.keys(invalidRows).length === 0) condition = serialize(draft.model);
    }
    setRowErrors(invalidRows);
    s.setErrors(next);
    if (Object.keys(next).length > 0 || Object.keys(invalidRows).length > 0) {
      // Fokus ke kontrol tak valid pertama setelah galat dirender.
      const el = e.target as HTMLFormElement;
      setTimeout(() => el.querySelector<HTMLElement>("[aria-invalid=true]")?.focus());
      return;
    }
    const body: RouteUpdate = { name: form.name.trim(), priority: prio };
    if (conditionChanged) body.condition = condition;
    const ok = await s.run(() => (route ? api.updateRoute(route, body) : api.addRoute(versionId, { name: form.name.trim(), priority: prio, condition })));
    if (ok) {
      if (!route) {
        setForm({ name: "", priority: "0" });
        setDraft(emptyDraft());
      }
      onDone();
    }
  };
  const id = (k: string) => `route-${versionId}-${k}`;
  return (
    <form className="flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-label={t(route ? "approval_flows.route.edit" : "approval_flows.route.title")}>
      {route ? null : <h4 className="font-semibold">{t("approval_flows.route.title")}</h4>}
      <Field id={id("name")} label={t("approval_flows.route.name")} error={s.errors.name}>
        {(p) => <Input {...p} autoComplete="off" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />}
      </Field>
      <Field id={id("priority")} label={t("approval_flows.route.priority")} error={s.errors.priority}>
        {(p) => <Input {...p} inputMode="numeric" value={form.priority} onChange={(e) => setForm((f) => ({ ...f, priority: e.target.value }))} />}
      </Field>
      <ConditionEditor
        id={id("condition")}
        draft={draft}
        errors={rowErrors}
        error={s.errors.condition}
        onChange={(d) => {
          setDraft(d);
          setConditionChanged(true);
          setRowErrors({});
          s.setErrors((prev) => Object.fromEntries(Object.entries(prev).filter(([k]) => k !== "condition")));
        }}
      />
      <FormError msg={s.formError} />
      <div>
        <Button type="submit" disabled={s.busy}>
          {t(route ? "common.save" : "approval_flows.route.submit")}
        </Button>
      </div>
    </form>
  );
}

const approverValue = (l: LevelRead) => l.approver_membership_id ?? l.approver_role_id ?? l.approver_ref ?? "";

/** Tambah jenjang, atau ubah `level` bila diberikan. */
function LevelForm({ api, versionId, routes, level, onForbidden, onStale, onDone }: FormProps & { routes: RouteRead[]; level?: LevelRead }) {
  const { t } = useI18n();
  const [form, setForm] = useState({
    route_id: routes[0]?.id ?? "",
    level_no: String(level?.level_no ?? 1),
    name: level?.name ?? "",
    approver_type: (level?.approver_type ?? "role") as ApproverType,
    value: level ? approverValue(level) : "",
  });
  const { roles, members, nameOf } = useApproverChoices();
  // Label anggota yang baru dipilih; kosong → nama dari daftar yang sudah dimuat.
  const [picked, setPicked] = useState("");
  const s = useSubmitter(["route_id", "level_no", "name", "approver_type", "membership_id", "role_id", "ref"], onForbidden, t, onStale);
  const valueField = form.approver_type === "user" ? "membership_id" : form.approver_type === "role" ? "role_id" : form.approver_type === "position" ? "ref" : null;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const next: Errors = {};
    const no = Number(form.level_no);
    if (!Number.isInteger(no) || no < 1 || no > 50) next.level_no = t("approval_flows.err.level_no");
    if (!form.name.trim()) next.name = t("approval_flows.err.required");
    if (valueField && !form.value.trim()) next[valueField] = t("approval_flows.err.required");
    s.setErrors(next);
    if (Object.keys(next).length > 0) return;
    const body: Parameters<typeof api.addLevel>[1] = { level_no: no, name: form.name.trim(), approver_type: form.approver_type };
    if (valueField) body[valueField] = form.value.trim();
    if (form.approver_type === "supervisor") body.ref = "1"; // satu tingkat di atas pengaju
    if (level) {
      const same = form.approver_type === level.approver_type && (!valueField || form.value.trim() === approverValue(level));
      const changes: LevelUpdate = same ? { level_no: no, name: body.name } : body;
      if (await s.run(() => api.updateLevel(level, changes))) onDone();
      return;
    }
    const routeId = routes.some((r) => r.id === form.route_id) ? form.route_id : routes[0]!.id;
    const ok = await s.run(() => api.addLevel(routeId, body));
    if (ok) {
      setForm((f) => ({ ...f, level_no: String(no + 1), name: "", value: "" }));
      setPicked("");
      onDone();
    }
  };
  const id = (k: string) => `level-${versionId}-${k}`;
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));
  return (
    <form className="flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-label={t(level ? "approval_flows.level.edit" : "approval_flows.level.title")}>
      {level ? null : (
        <>
          <h4 className="font-semibold">{t("approval_flows.level.title")}</h4>
          <Field id={id("route")} label={t("approval_flows.level.route")} error={s.errors.route_id}>
            {(p) => (
              <Select {...p} value={form.route_id} onChange={set("route_id")}>
                {routes.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </>
      )}
      <Field id={id("level_no")} label={t("approval_flows.level.level_no")} error={s.errors.level_no}>
        {(p) => <Input {...p} inputMode="numeric" value={form.level_no} onChange={set("level_no")} />}
      </Field>
      {level ? <p className="text-muted">{t("approval_flows.level.swap_hint")}</p> : null}
      <Field id={id("name")} label={t("approval_flows.level.name")} error={s.errors.name}>
        {(p) => <Input {...p} autoComplete="off" value={form.name} onChange={set("name")} />}
      </Field>
      <Field id={id("approver_type")} label={t("approval_flows.level.approver_type")} error={s.errors.approver_type}>
        {(p) => (
          <Select
            {...p}
            value={form.approver_type}
            onChange={(e) => {
              setForm((f) => ({ ...f, approver_type: e.target.value as ApproverType, value: "" }));
              setPicked("");
            }}
          >
            {APPROVER_TYPES.map((ty) => (
              <option key={ty} value={ty}>
                {t(`approval_flows.type.${ty}`)}
              </option>
            ))}
          </Select>
        )}
      </Field>
      {valueField ? (
        <Field
          id={id("value")}
          label={t(`approval_flows.level.${(valueField === "role_id" && roles) || (valueField === "membership_id" && members) ? "pick" : "value"}.${valueField}`)}
          error={s.errors[valueField]}
        >
          {(p) =>
            valueField === "role_id" && roles ? (
              <Select {...p} value={form.value} onChange={set("value")}>
                <option value="">{t("approval_flows.level.pick.placeholder")}</option>
                {form.value && !roles.some((r) => r.id === form.value) ? <option value={form.value}>{nameOf("role", form.value)}</option> : null}
                {roles.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.label}
                  </option>
                ))}
              </Select>
            ) : valueField === "membership_id" && members ? (
              <Lookup
                {...p}
                id={id("value")}
                source={members}
                value={form.value}
                label={form.value ? picked || nameOf("user", form.value) : ""}
                onChange={(value, label) => {
                  setForm((f) => ({ ...f, value }));
                  setPicked(label);
                }}
              />
            ) : (
              <Input {...p} autoComplete="off" value={form.value} onChange={set("value")} />
            )
          }
        </Field>
      ) : (
        <p className="text-muted">{t("approval_flows.level.supervisor_hint")}</p>
      )}
      {form.approver_type === "position" || form.approver_type === "supervisor" ? <p className="text-muted">{t("approval_flows.level.type_unavailable")}</p> : null}
      <FormError msg={s.formError} />
      <div>
        <Button type="submit" disabled={s.busy}>
          {t(level ? "common.save" : "approval_flows.level.submit")}
        </Button>
      </div>
    </form>
  );
}
