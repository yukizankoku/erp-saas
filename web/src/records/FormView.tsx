import {
  Badge, Button, Dialog, DialogClose, DialogContent, Input, Select, Tabs, TabsContent, TabsList, TabsTrigger,
} from "@erp/ui";
import { useEffect, useId, useMemo, useRef, useState } from "react";

import { useI18n } from "../i18n-context";
import { Lookup } from "./Lookup";
import { allowedActions, canWrite, labelText, readableFields, safeGet, safeSet } from "./meta";
import type { ActionMeta, Can, FieldMeta, LookupSource, ModelMeta, Row } from "./meta";

const NUM_RE = /^-?\d+(\.\d+)?$/;
const GENERAL_TAB = "records.tab.general";
const SIDE_TABS = ["activity", "history", "attachments", "approval"] as const;

export function validateField(f: FieldMeta, v: unknown): "required" | "number" | null {
  const empty = v === undefined || v === null || v === "";
  if (f.required && f.type !== "boolean" && empty) return "required";
  if ((f.type === "number" || f.type === "money") && !empty && !NUM_RE.test(String(v).trim())) return "number";
  return null;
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
  debounceMs?: number;
}

export function FormView({ model, can, initial, onSave, onAction, onCancel, lookups, debounceMs = 500 }: FormViewProps) {
  const { t, locale } = useI18n();
  const uid = useId();
  const idKey = model.idKey ?? "id";
  const draftKey = `erp.draft.${model.key}.${String(initial?.[idKey] ?? "new")}`;
  const wf = model.workflow;

  const [init] = useState(() => {
    const base: Row = { ...(initial ?? {}) };
    if (wf && base[wf.field] === undefined) base[wf.field] = wf.states[0]?.value;
    const raw = safeGet(draftKey);
    if (raw) {
      try {
        const d: unknown = JSON.parse(raw);
        if (d && typeof d === "object") return { values: { ...base, ...(d as Row) }, restored: true };
      } catch { /* draft rusak: abaikan */ }
    }
    return { values: base, restored: false };
  });
  const [values, setValues] = useState<Row>(init.values);
  const [hasDraft, setHasDraft] = useState(init.restored);
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState<ActionMeta | null>(null);
  const dirty = useRef(false);

  const fields = useMemo(() => readableFields(model, can), [model, can]);
  const status = wf ? String(values[wf.field] ?? "") : undefined;
  const actions = allowedActions(model, status, can);

  // Autosave draft (debounced). Hanya field yang boleh ditulis & dibaca.
  useEffect(() => {
    if (!dirty.current) return;
    const id = setTimeout(() => {
      const draft: Row = {};
      for (const f of fields) {
        if (!canWrite(f, can)) continue;
        draft[f.key] = values[f.key];
        if (f.ref) draft[f.ref.labelField] = values[f.ref.labelField];
      }
      safeSet(draftKey, JSON.stringify(draft));
      setHasDraft(true);
    }, debounceMs);
    return () => clearTimeout(id);
  }, [values, fields, can, draftKey, debounceMs]);

  const errors: Record<string, "required" | "number" | null> = {};
  for (const f of fields) if (canWrite(f, can)) errors[f.key] = validateField(f, values[f.key]);
  const shown = (k: string) => (touched.has(k) ? errors[k] : null);
  const touch = (k: string) => setTouched((s) => new Set(s).add(k));
  const set = (k: string, v: unknown) => { dirty.current = true; setValues((s) => ({ ...s, [k]: v })); };
  const valid = () => {
    setTouched(new Set(fields.map((f) => f.key)));
    return Object.values(errors).every((e) => !e);
  };

  const discard = () => {
    safeSet(draftKey, null);
    dirty.current = false;
    setValues({ ...(initial ?? {}), ...(wf && initial?.[wf.field] === undefined ? { [wf.field]: wf.states[0]?.value } : {}) });
    setHasDraft(false);
  };
  const save = () => {
    if (!valid()) return;
    safeSet(draftKey, null);
    setHasDraft(false);
    dirty.current = false;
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
    const writable = canWrite(f, can) && wf?.field !== f.key;
    const err = shown(f.key);
    const common = {
      id,
      disabled: !writable,
      readOnly: !writable,
      "aria-invalid": err ? true : undefined,
      "aria-describedby": err ? `${id}-err` : undefined,
      "aria-required": f.required || undefined,
      onBlur: () => touch(f.key),
    } as const;
    const v = values[f.key];
    let input;
    if (f.type === "boolean") {
      input = (
        <input type="checkbox" id={id} checked={v === true} disabled={!writable}
          onChange={(e) => set(f.key, e.target.checked)} />
      );
    } else if (f.type === "reference" && f.ref && lookups?.[f.ref.model]) {
      const lf = f.ref.labelField;
      input = (
        <Lookup id={id} source={lookups[f.ref.model]!} disabled={!writable} value={String(v ?? "")}
          label={String(values[lf] ?? "")} onBlur={() => touch(f.key)}
          aria-invalid={err ? true : undefined} aria-describedby={err ? `${id}-err` : undefined}
          aria-required={f.required || undefined}
          onChange={(rid, rlabel) => { dirty.current = true; setValues((s) => ({ ...s, [f.key]: rid, [lf]: rlabel })); }} />
      );
    } else if (f.type === "select") {
      input = (
        <Select {...common} value={String(v ?? "")} onChange={(e) => set(f.key, e.target.value)}>
          <option value="">{t("records.choose")}</option>
          {f.options?.map((o) => <option key={o.value} value={o.value}>{labelText(o, t, locale)}</option>)}
        </Select>
      );
    } else {
      input = (
        <Input {...common} type={f.type === "date" ? "date" : "text"}
          inputMode={f.type === "number" || f.type === "money" ? "decimal" : undefined}
          className={f.type === "number" || f.type === "money" ? "text-right tabular-nums" : undefined}
          value={String(v ?? "")} onChange={(e) => set(f.key, e.target.value)} />
      );
    }
    return (
      <div key={f.key}>
        <label htmlFor={id} className="mb-1 block">
          {labelText(f, t, locale)}{f.required && <span aria-hidden="true" className="text-danger"> *</span>}
        </label>
        {input}
        {err && <p id={`${id}-err`} role="alert" className="mt-1 text-danger">{t(`validation.${err}`)}</p>}
      </div>
    );
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_18rem]">
      <form noValidate className="min-w-0 space-y-4" onSubmit={(e) => { e.preventDefault(); save(); }}>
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
        {hasDraft && (
          <p role="status" className="flex items-center gap-2 rounded-md bg-info-bg px-3 py-2 text-info">
            {t("records.draft.saved")}
            <Button variant="ghost" onClick={discard}>{t("records.draft.discard")}</Button>
          </p>
        )}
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
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary">{t("common.save")}</Button>
          {actions.map((a) => (
            <Button key={a.key} variant={a.risky ? "danger" : "secondary"} onClick={() => run(a)}>{t(a.labelKey)}</Button>
          ))}
          {onCancel && <Button variant="ghost" onClick={onCancel}>{t("common.cancel")}</Button>}
        </div>
      </form>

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
