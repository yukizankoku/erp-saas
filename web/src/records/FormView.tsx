import {
  Badge, Button, Dialog, DialogClose, DialogContent, Input, Select, Tabs, TabsContent, TabsList, TabsTrigger,
} from "@erp/ui";
import { ApiError } from "@erp/api-client";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { RecordSource } from "./api";
import { ApiLookup } from "./ApiLookup";
import { asMoney, customChange, isHiddenRef } from "./custom";
import { AttachmentsPanel } from "./AttachmentsPanel";
import { HistoryPanel } from "./HistoryPanel";
import { DateInput, INCOMPLETE, MoneyInput, MultiChoice } from "./CustomInputs";
import { draftable, draftKey, fits, loadDraft, writeDraft } from "./drafts";
import { Lookup } from "./Lookup";
import { isNumeric } from "./format";
import { NumberInput } from "./NumberInput";
import { allowedActions, canWrite, labelText, readableFields, rebase } from "./meta";
import type { ActionMeta, Can, FieldMeta, LookupSource, ModelMeta, Row } from "./meta";

const NUM_RE = /^-?\d+(\.\d+)?$/;
const AUDIT_FIELDS = new Set(["created_at", "updated_at", "created_by"]);
const GENERAL_TAB = "records.tab.general";
const SIDE_TABS = ["activity", "history", "attachments", "approval"] as const;

type FieldIssue = "required" | "number" | "integer" | "currency" | "date";

export function validateField(f: FieldMeta, value: unknown): FieldIssue | null {
  const money = asMoney(value);
  const v = money ? money.amount : value;
  const empty = v === undefined || v === null || String(v).trim() === "" || (Array.isArray(v) && v.length === 0);
  if (empty) return f.required && f.type !== "boolean" && !isHiddenRef(f, v) ? "required" : null;
  if ((f.type === "number" || f.type === "money") && !NUM_RE.test(String(v).trim())) return "number";
  if (f.scale === 0 && String(v).includes(".")) return "integer";
  if (money && !f.currency && !/^[A-Z]{3}$/.test(money.currency)) return "currency";
  return v === INCOMPLETE && (f.type === "date" || f.type === "datetime") ? "date" : null;
}

export interface FormViewProps {
  model: ModelMeta;
  can: Can;
  /** Nilai awal; kosong = record baru. */
  initial?: Row;
  onSave?: (values: Row) => void;
  /** Dipanggil setelah aksi workflow (dikonfirmasi bila risky). */
  onAction?: (action: ActionMeta, values: Row) => void;
  onCancel?: () => void;
  /** Sumber lookup per `ref.model` untuk field reference. */
  lookups?: Record<string, LookupSource>;
  /** Mode API: record dimuat (bila `id` diisi) dan disimpan lewat endpoint model. */
  record?: { source: RecordSource; companyId: string; id?: string };
  onSaved?: (row: Row) => void;
  /** Versi basi: record terbaru sudah dimuat ke form; pemanggil bisa memuat ulang daftarnya. */
  onConflict?: () => void;
  forbiddenMessage?: string;
  /** Dipanggil pada setiap percobaan simpan, sebelum validasi. */
  onSubmit?: () => void;
  /** Mode API, record yang sudah ada: isi tambahan di bawah field (mis. logo) yang menyimpan sendiri. */
  extra?: (ctx: RecordContext) => ReactNode;
}

export interface RecordContext {
  row: Row;
  /** Pakai versi terbaru hasil simpanan `extra`; isian yang belum disimpan dipertahankan. */
  replace: (row: Row) => void;
  /** Muat ulang record (mis. versinya basi). */
  refresh: () => void;
  /** Ada isian yang belum disimpan. */
  dirty: boolean;
}

export function FormView(props: FormViewProps) {
  const { record, model, initial } = props;
  if (record) return <ApiForm {...props} record={record} />;
  const id = initial?.[model.idKey ?? "id"];
  return <Form {...props} draft={draftKey({ userId: "demo", tenantId: "", companyId: "", model: model.key, id: id === undefined ? undefined : String(id) })} />;
}

const blank = (v: unknown) => v === undefined || v === null || v === "";
const same = (a: unknown, b: unknown) => (blank(a) && blank(b)) || JSON.stringify(a) === JSON.stringify(b);

/** Body POST (field terisi) atau PATCH (field yang berubah saja); read-only/immutable tidak dikirim. */
function requestBody(fields: FieldMeta[], can: Can, values: Row, before: Row | null): Row {
  const out: Row = {};
  const clean = (f: FieldMeta, v: unknown) => (typeof v === "string" ? v.trim() : v) ?? (f.type === "text" ? "" : null);
  for (const f of fields) {
    if (!canWrite(f, can) || (before && f.immutable)) continue;
    if (f.custom) {
      const change = customChange(f, values[f.key], before);
      if (change) out[f.key] = change.value;
      continue;
    }
    const v = clean(f, values[f.key]);
    if (before) {
      if (v !== clean(f, before[f.key])) out[f.key] = v === "" && (f.type !== "text" || f.nullable) ? null : v;
    } else if (!blank(v)) out[f.key] = v;
  }
  return out;
}

function ApiForm({ record, model, can, onSaved, onConflict, forbiddenMessage, extra, ...rest }: FormViewProps & { record: NonNullable<FormViewProps["record"]> }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { source, id } = record;
  const auth = useOptionalAuth();
  const [row, setRow] = useState<Row | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Sumber dibaca lewat ref: identitasnya boleh berganti tanpa memuat ulang record.
  const src = useRef(source);
  useEffect(() => {
    src.current = source;
  });

  useEffect(() => {
    if (!id) return;
    let live = true;
    src.current.get(id).then(
      (r) => live && setRow(r),
      (e: unknown) => live && setLoadError(e),
    );
    return () => {
      live = false;
    };
  }, [id, attempt]);

  if (id && !row) {
    return loadError ? (
      <div role="alert" className="flex items-center gap-2 text-danger">
        {errorMessage(loadError)}
        <Button variant="secondary" onClick={() => { setLoadError(null); setAttempt((n) => n + 1); }}>{t("org.retry")}</Button>
      </div>
    ) : <p role="status" className="text-muted">{t("page.loading")}</p>;
  }

  const wf = model.workflow;
  const locked = !!wf && !!row && wf.states.some((s) => s.locked && s.value === row[wf.field]);
  const allowed = !locked && model.actions?.[id ? "edit" : "create"] === true;
  const draft = allowed && auth?.user && auth.activeTenantId
    ? draftKey({ userId: auth.user.id, tenantId: auth.activeTenantId, companyId: record.companyId, model: model.key, id })
    : null;

  const save = async (values: Row) => {
    setMessage(null);
    setServerErrors({});
    const body = requestBody(readableFields(model, can), can, values, row);
    if (row && Object.keys(body).length === 0) return setMessage(t("records.form.no_change"));
    setBusy(true);
    try {
      const saved = id && row ? await source.update(id, row.version, body) : await source.create(body);
      if (draft) writeDraft(draft, null); // sebelum `onSaved`: form berikutnya tidak boleh memulihkannya
      onSaved?.(saved);
    } catch (e) {
      if (id && e instanceof ApiError && (e.code === "record.version_conflict" || e.status === 412)) {
        try {
          setRow(await source.get(id));
          setMessage(t("records.form.conflict"));
          onConflict?.();
        } catch (reloadError) {
          setMessage(errorMessage(reloadError));
        }
      } else if (isForbidden(e)) setMessage(forbiddenMessage ?? errorMessage(e));
      else {
        const byField: Record<string, string> = {};
        // Pesan per field dari server sudah dalam bahasa pengguna (`Accept-Language`).
        const custom = e instanceof ApiError && (e.code === "custom_field.invalid" || e.code === "record.field_invalid");
        if (e instanceof ApiError && e.status === 422) {
          for (const fe of e.fieldErrors) {
            const last = String(fe.loc.at(-1));
            const key = fe.loc.at(-2) === "custom_fields" ? `cf.${last}` : last;
            if (model.fields.some((f) => f.key === key)) byField[key] = (custom && fe.msg) || t("records.form.invalid_field");
          }
        }
        setServerErrors(byField);
        if (Object.keys(byField).length === 0) setMessage((custom && e.fieldErrors[0]?.msg) || errorMessage(e));
      }
    } finally {
      setBusy(false);
    }
  };

  const entityType = model.panels?.includes("audit") ? model.endpoints?.audit_entity_type : undefined;
  const refresh = () => {
    onConflict?.();
    source.get(id!).then(setRow, (e: unknown) => setMessage(errorMessage(e)));
  };
  const form = (
    <Form {...rest} model={model} can={can} initial={row ?? undefined} companyId={record.companyId} serverErrors={serverErrors}
      message={message} busy={busy} canSave={allowed} draft={draft} onSave={(v) => void save(v)}
      extraNode={row && extra && ((dirty) => extra({ row, replace: setRow, refresh, dirty }))} />
  );
  const attachments = model.panels?.includes("attachments");
  if (!id || !row || !(entityType || attachments)) return form;
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
      {form}
      <div className="flex min-w-0 flex-col gap-4 self-start">
        {attachments && <AttachmentsPanel parentModel={model.key} id={id} companyId={record.companyId} canAttach={model.canAttach === true && !locked} canDelete={model.canDeleteFiles === true && !locked}
          approval={wf?.field === "approval_status" ? String(row[wf.field]) : undefined} />}
        {/* Versi baru = riwayat dimuat ulang. */}
        {entityType && <HistoryPanel key={`${id}:${String(row.version)}`} model={model} can={can} entityType={entityType} id={id} row={row} />}
      </div>
    </div>
  );
}

interface FormProps extends FormViewProps {
  /** Ada = mode API: tanpa panel samping; reference memakai `ApiLookup`. */
  companyId?: string;
  serverErrors?: Record<string, string>;
  message?: string | null;
  busy?: boolean;
  canSave?: boolean;
  /** Kunci penyimpanan draf; kosong = isian tidak disimpan. */
  draft?: string | null;
  extraNode?: ((dirty: boolean) => ReactNode) | null;
}

function Form({
  model, can, initial, onSave, onSubmit, onAction, onCancel, lookups, draft = null, companyId, serverErrors, message, busy, canSave = true, extraNode,
}: FormProps) {
  const api = companyId !== undefined;
  const { t, locale } = useI18n();
  const uid = useId();
  const idKey = model.idKey ?? "id";
  const existing = initial?.[idKey] !== undefined;
  const wf = model.workflow;

  const [init] = useState(() => {
    const base: Row = { ...(initial ?? {}) };
    if (wf && base[wf.field] === undefined) base[wf.field] = wf.states[0]?.value;
    if (!initial) for (const f of model.fields) if (f.defaultValue !== undefined && canWrite(f, can)) base[f.key] = f.defaultValue;
    const saved = draft ? loadDraft(draft, model.fields) : null;
    // Hanya isian yang (masih) boleh ditulis dan memang berbeda dari data terbaru.
    const kept = model.fields.filter((f) => saved && Object.hasOwn(saved.values, f.key) && canWrite(f, can)
      && !(existing && f.immutable) && f.key !== wf?.field && draftable(f) && fits(f, saved.values[f.key]) && !same(saved.values[f.key], base[f.key]));
    const labels = api ? [] : kept.flatMap((f) => (f.ref ? [f.ref.labelField] : []));
    const values: Row = { ...base };
    for (const k of [...kept.map((f) => f.key), ...labels]) values[k] = saved!.values[k];
    const omitted = Array.isArray(saved?.omitted) ? model.fields.filter((f) => !draftable(f) && canWrite(f, can) && saved.omitted!.includes(f.key)) : [];
    return { base, values, kept, omitted, version: saved?.version, stale: existing && kept.length > 0 && saved!.version !== base.version };
  });
  const [values, setValues] = useState<Row>(init.values);
  const [restored, setRestored] = useState(init.kept.length > 0);
  const formRef = useRef<HTMLFormElement>(null);
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState<ActionMeta | null>(null);
  const dirty = useRef(false);
  /** Versi saat isian mulai diubah: bertahan sampai disimpan atau dibuang, supaya perubahan orang lain tetap diperingatkan. */
  const since = useRef<{ version: unknown } | null>(init.kept.length > 0 ? { version: init.version } : null);
  /** Isian yang hilang saat pemulihan: tetap diingatkan sampai draf ini selesai. */
  const lost = useRef(init.omitted.map((f) => f.key));
  // Errors server hilang begitu field-nya diubah.
  const [edited, setEdited] = useState<{ of: unknown; keys: Set<string> }>({ of: serverErrors, keys: new Set() });
  if (edited.of !== serverErrors) setEdited({ of: serverErrors, keys: new Set() });
  const [base, setBase] = useState(initial);
  if (api && initial !== base) {
    // Versi terbaru dimuat (konflik): isian pengguna dipertahankan, sisanya ikut server.
    setBase(initial);
    setValues((v) => rebase(v, base ?? {}, initial ?? {}));
  }

  // Form API: kolom audit yang hanya-baca bukan isian (tetap tampil di list).
  const fields = useMemo(
    () => readableFields(model, can)
      .filter((f) => !(api && ((f.readOnly && AUDIT_FIELDS.has(f.key)) || f.key === wf?.field))) // status = deretan lencana
      .map((f) => (f.autoNumber ? { ...f, ...(existing ? { required: true } : { hintKey: "records.form.auto_number" }) } : f)),
    [model, can, api, existing, wf],
  );
  const status = wf ? String(values[wf.field] ?? "") : undefined;
  const actions = api ? [] : allowedActions(model, status, can); // mode API: aksi milik pemanggil (`extra`)

  // Simpan otomatis isian yang diubah. Selama menyimpan ke server tidak ditulis: draf dibuang begitu berhasil.
  const start = initial ?? init.base;
  useEffect(() => {
    if (!dirty.current || !draft || busy) return;
    const changed: Row = {};
    const omitted = new Set(lost.current);
    for (const f of fields) {
      const v = values[f.key];
      if (!canWrite(f, can) || v === INCOMPLETE || same(v, start[f.key])) continue;
      if (!draftable(f)) {
        omitted.add(f.key);
        continue;
      }
      changed[f.key] = v ?? null;
      if (!api && f.ref) changed[f.ref.labelField] = values[f.ref.labelField];
    }
    if (Object.keys(changed).length === 0) since.current = null;
    else since.current ??= { version: start.version };
    writeDraft(draft, since.current && { version: since.current.version, values: changed, ...(omitted.size > 0 ? { omitted: [...omitted] } : {}) });
  }, [values, fields, can, draft, busy, start, api]);

  const errors: Record<string, FieldIssue | null> = {};
  for (const f of fields) if (canWrite(f, can)) errors[f.key] = validateField(f, values[f.key]);
  const shown = (k: string) => (touched.has(k) ? errors[k] : null);
  const touch = (k: string) => setTouched((s) => new Set(s).add(k));
  const set = (k: string, v: unknown) => {
    dirty.current = true;
    setEdited((e) => ({ ...e, keys: new Set(e.keys).add(k) }));
    setValues((s) => ({ ...s, [k]: v }));
  };
  const valid = () => {
    setTouched(new Set(fields.map((f) => f.key)));
    return Object.values(errors).every((e) => !e);
  };

  const forget = () => {
    if (draft) writeDraft(draft, null);
    dirty.current = false;
    since.current = null;
    lost.current = [];
    setRestored(false);
  };
  const discard = () => {
    forget();
    setTouched(new Set());
    setValues({ ...start, ...(wf && start[wf.field] === undefined ? { [wf.field]: wf.states[0]?.value } : {}) });
    formRef.current?.querySelector<HTMLElement>("input:enabled, select:enabled, textarea:enabled")?.focus(); // tombolnya hilang
  };
  const save = () => {
    if (!canSave || busy) return;
    onSubmit?.();
    if (!valid()) return;
    if (!api) forget(); // mode API: dibuang setelah server menerima
    onSave?.(values);
  };
  const run = (a: ActionMeta) => {
    if (a.risky) return setPending(a);
    apply(a);
  };
  const apply = (a: ActionMeta) => {
    if (!valid()) return;
    const next = { ...values, [wf!.field]: a.to };
    setValues(next);
    onAction?.(a, next);
  };

  const tabs = [...new Set(fields.map((f) => f.tab ?? GENERAL_TAB))];

  const renderField = (f: FieldMeta) => {
    const id = `${uid}-${f.key}`;
    const writable = canSave && canWrite(f, can) && wf?.field !== f.key && !(existing && f.immutable);
    const local = shown(f.key);
    const err = local ? t(`validation.${local}`) : edited.keys.has(f.key) ? undefined : serverErrors?.[f.key];
    const hidden = isHiddenRef(f, values[f.key]);
    const hint = hidden ? "records.ref.hidden" : f.hintKey;
    const described = [err && `${id}-err`, hint && `${id}-hint`].filter(Boolean).join(" ") || undefined;
    const common = {
      id,
      disabled: !writable,
      readOnly: !writable,
      "aria-invalid": err ? true : undefined,
      "aria-describedby": described,
      "aria-required": f.required || undefined,
      onBlur: () => touch(f.key),
    } as const;
    const v = values[f.key];
    const special = { ...common, value: v, onChange: (next: unknown) => set(f.key, next) };
    let input;
    if (f.type === "boolean") {
      input = (
        <input type="checkbox" id={id} checked={v === true} disabled={!writable}
          onChange={(e) => set(f.key, e.target.checked)} />
      );
    } else if (f.type === "reference" && f.ref && (api || lookups?.[f.ref.model])) {
      const lf = f.ref.labelField;
      const shared = {
        id, disabled: !writable, value: String(v ?? ""), onBlur: () => touch(f.key), "aria-invalid": err ? true : undefined,
        "aria-describedby": described, "aria-required": f.required || undefined,
      };
      const source = lookups?.[f.ref.model];
      // Dari API `ref.labelField` adalah field milik target; label di baris induk bernama `<field>_label`.
      input = source ? (
        <Lookup {...shared} source={source} label={String(values[lf] ?? "")}
          onChange={(rid, rlabel) => { set(f.key, rid); setValues((s) => ({ ...s, [lf]: rlabel })); }} />
      ) : (
        <ApiLookup {...shared} target={f.ref.model} companyId={companyId!}
          rowLabel={v === initial?.[f.key] ? (values[`${f.key}_label`] as string | undefined) : undefined}
          onChange={(rid) => set(f.key, rid)} />
      );
    } else if (f.type === "select" && f.multiple) {
      input = <MultiChoice {...special} field={f} labelledBy={`${id}-label`} />;
    } else if (f.type === "money" && f.custom) {
      input = <MoneyInput {...special} field={f} label={labelText(f, t, locale)} />;
    } else if (f.type === "date" || f.type === "datetime") {
      input = <DateInput {...special} type={f.type} />;
    } else if (f.type === "select" || f.options) {
      // Angka dengan pilihan tetap (mis. bulan) disimpan sebagai angka.
      const pick = (next: string) => set(f.key, f.type === "number" && next ? Number(next) : next);
      input = (
        <Select {...common} value={String(v ?? "")} onChange={(e) => pick(e.target.value)}>
          <option value="">{t("records.choose")}</option>
          {f.options?.map((o) => <option key={o.value} value={o.value}>{labelText(o, t, locale)}</option>)}
        </Select>
      );
    } else if (f.widget === "textarea") {
      input = (
        <textarea {...common} rows={3} maxLength={f.maxLength} value={String(v ?? "")} onChange={(e) => set(f.key, e.target.value)}
          className="w-full rounded-md border border-border bg-surface px-3 py-2" />
      );
    } else if (isNumeric(f)) {
      input = (
        <NumberInput {...common} list={f.suggestions && `${id}-list`} className="text-right tabular-nums"
          value={String(v ?? "")} onChange={(next) => set(f.key, next)} />
      );
    } else {
      input = (
        <Input {...common} maxLength={f.maxLength} autoComplete="off" list={f.suggestions && `${id}-list`}
          value={String(v ?? "")} onChange={(e) => set(f.key, e.target.value)} />
      );
    }
    return (
      <div key={f.key}>
        <label id={`${id}-label`} htmlFor={f.multiple ? undefined : id} className="mb-1 block">
          {labelText(f, t, locale)}{f.required && <span aria-hidden="true" className="text-danger"> *</span>}
        </label>
        {input}
        {f.suggestions && <datalist id={`${id}-list`}>{f.suggestions.map((s) => <option key={s} value={s} />)}</datalist>}
        {hint && <p id={`${id}-hint`} className="mt-1 text-muted">{t(hint)}</p>}
        {err && <p id={`${id}-err`} role="alert" className="mt-1 text-danger">{err}</p>}
      </div>
    );
  };

  return (
    <div className={api ? "" : "grid gap-4 lg:grid-cols-[1fr_18rem]"}>
      <form ref={formRef} noValidate className="min-w-0 space-y-4" onSubmit={(e) => { e.preventDefault(); save(); }}>
        {wf && (
          <ol className="flex flex-wrap gap-2" aria-label={t("records.status")}>
            {wf.states.map((s) => (
              <li key={s.value} aria-current={s.value === status ? "step" : undefined}>
                <Badge tone={s.value === status ? s.tone : "neutral"} className={s.value === status ? "ring-2 ring-primary" : "opacity-70"}>
                  {t(s.labelKey)}
                </Badge>
              </li>
            ))}
          </ol>
        )}
        {restored && (
          <p role="status" className="flex flex-wrap items-center gap-2 rounded-md bg-info-bg px-3 py-2 text-info">
            {t(init.stale ? "records.draft.restored_stale" : "records.draft.restored", { fields: init.kept.map((f) => labelText(f, t, locale)).join(", ") })}
            {init.omitted.length > 0 && ` ${t("records.draft.omitted", { fields: init.omitted.map((f) => labelText(f, t, locale)).join(", ") })}`}
            <Button variant="ghost" onClick={discard}>{t("records.draft.discard")}</Button>
          </p>
        )}
        {tabs.length === 1 ? (
          <div className="grid gap-3 sm:grid-cols-2">{fields.map(renderField)}</div>
        ) : (
          <Tabs defaultValue={tabs[0]}>
            <TabsList aria-label={t(model.labelKey)}>
              {tabs.map((tab) => <TabsTrigger key={tab} value={tab}>{t(tab)}</TabsTrigger>)}
            </TabsList>
            {tabs.map((tab) => (
              <TabsContent key={tab} value={tab} className="grid gap-3 pt-4 sm:grid-cols-2">
                {fields.filter((f) => (f.tab ?? GENERAL_TAB) === tab).map(renderField)}
              </TabsContent>
            ))}
          </Tabs>
        )}
        {extraNode?.(Object.keys(requestBody(fields, can, values, initial ?? null)).length > 0)}
        {message && <p role="alert" className="text-danger">{message}</p>}
        <div className="flex flex-wrap gap-2">
          {canSave && <Button type="submit" variant="primary" disabled={busy}>{t("common.save")}</Button>}
          {actions.map((a) => (
            <Button key={a.key} variant={a.risky ? "danger" : "secondary"} onClick={() => run(a)}>{t(a.labelKey)}</Button>
          ))}
          {onCancel && <Button variant="ghost" onClick={() => { forget(); onCancel(); }}>{t("common.cancel")}</Button>}
        </div>
      </form>

      {!api && (
        <aside aria-label={t("records.side")} className="min-w-0 rounded-lg border border-border p-3">
          <Tabs defaultValue={SIDE_TABS[0]}>
            <TabsList aria-label={t("records.side")}>
              {SIDE_TABS.map((k) => <TabsTrigger key={k} value={k}>{t(`records.side.${k}`)}</TabsTrigger>)}
            </TabsList>
            {SIDE_TABS.map((k) => (
              <TabsContent key={k} value={k}><p className="text-muted">{t("records.side.empty")}</p></TabsContent>
            ))}
          </Tabs>
        </aside>
      )}

      <Dialog open={pending !== null} onOpenChange={(o) => { if (!o) setPending(null); }}>
        {pending && (
          <DialogContent title={t("records.confirm.title")} description={t("records.confirm.body", { action: t(pending.labelKey) })}>
            <div className="flex justify-end gap-2 p-4">
              <DialogClose asChild><Button>{t("common.cancel")}</Button></DialogClose>
              <Button variant="danger" onClick={() => { const a = pending; setPending(null); apply(a); }}>
                {t(pending.labelKey)}
              </Button>
            </div>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}
