import { ApiError } from "@erp/api-client";
import { Button, Input, Select } from "@erp/ui";
import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";

import { useErrorMessage } from "../auth/errors";
import type { Role } from "../iam/api";
import { useI18n } from "../i18n-context";
import type { Definition, FieldsApi } from "./api";
import { BLANK, FIELD_TYPES, bodyOf, changesOf, hasLimits, hasScale, isChoice, keyFrom, mergeValues, validate, valuesOf } from "./definition";
import type { CustomType, FormErrors, Values } from "./definition";
import { OptionsEditor } from "./OptionsEditor";
import { RoleLimit } from "./RoleLimit";
import { NumberInput } from "../records/NumberInput";

interface Props {
  api: FieldsApi;
  modelKey: string;
  /** Jenis data yang bisa dirujuk field bertipe rujukan. */
  targets: string[];
  roles: Role[] | null;
  /** Pilihan "berlaku untuk" saat membuat: `null` = semua perusahaan. */
  places: { id: string | null; name: string }[];
  placeName: (companyId: string | null) => string;
  editing: Definition | null;
  onSaved: (row: Definition) => void;
  onCancel: () => void;
}

export function FieldForm({ api, modelKey, targets, roles, places, placeName, editing, onSaved, onCancel }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [base, setBase] = useState(editing);
  const [form, setForm] = useState<Values>(editing ? valuesOf(editing) : BLANK);
  const [typedKey, setTypedKey] = useState<string | null>(null);
  const [place, setPlace] = useState(places[0]?.id ?? "");
  const [errors, setErrors] = useState<FormErrors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [reloaded, setReloaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);

  const fieldKey = typedKey ?? keyFrom(form.label_id);
  const type = form.field_type;
  const set = <K extends keyof Values>(k: K, v: Values[K]) => setForm((p) => ({ ...p, [k]: v }));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setFailure(null);
    setReloaded(false);
    const found = validate(form, base ? null : fieldKey);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    const changes = base ? changesOf(form, base) : null;
    if (changes && Object.keys(changes).length === 0) return setFailure(t("custom_fields.no_changes"));
    setBusy(true);
    try {
      const saved =
        base && changes
          ? await api.update(base, changes)
          : await api.create({ ...bodyOf(form), model_key: modelKey, field_key: fieldKey, field_type: type, company_id: place || null });
      onSaved(saved);
    } catch (err) {
      setBusy(false);
      if (err instanceof ApiError && err.code === "record.version_conflict") return setConflict(true);
      if (err instanceof ApiError && err.code === "org.code_conflict") return setErrors({ field_key: "custom_fields.err.key_taken" });
      if (err instanceof ApiError && (err.code === "custom_field.key_reserved" || err.code === "custom_field.type_mismatch")) return setErrors({ field_key: err.i18nKey });
      setFailure(errorMessage(err));
    }
  };

  /** Muat versi server terbaru; isian yang sudah diubah user dipertahankan. */
  const reload = async () => {
    if (!base) return;
    setBusy(true);
    try {
      const fresh = await api.get(base.id);
      setForm(mergeValues(form, base, fresh));
      setBase(fresh);
      setConflict(false);
      setReloaded(true);
    } catch (err) {
      setFailure(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const problem = (k: keyof FormErrors) =>
    errors[k] ? (
      <span id={`cfd-${k}-err`} className="text-danger">
        {t(errors[k])}
      </span>
    ) : null;
  const aria = (k: keyof FormErrors, hint?: string) => ({
    "aria-invalid": errors[k] ? true : undefined,
    "aria-describedby": [hint, errors[k] ? `cfd-${k}-err` : ""].filter(Boolean).join(" ") || undefined,
  });
  const check = (k: "required" | "filterable" | "personal" | "active", hint?: ReactNode, locked = false) => (
    <label className="flex items-start gap-2">
      <input type="checkbox" className="mt-1" disabled={locked} checked={form[k]} onChange={(e) => set(k, e.target.checked)} />
      <span>
        {t(`custom_fields.form.${k}`)}
        {hint ? <span className="block text-muted">{hint}</span> : null}
      </span>
    </label>
  );

  return (
    <form className="mt-4 flex max-w-xl flex-col gap-4" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="cfd-title">
      <h2 id="cfd-title" className="text-lg font-semibold">
        {base ? t("custom_fields.form.edit_title", { name: base.label.id ?? base.field_key }) : t("custom_fields.form.title", { model: t(`model.${modelKey}`) })}
      </h2>
      {base ? (
        <p className="break-words text-muted">
          {t(`model.${modelKey}`)} · {t(`custom_fields.type.${type}`)} · {placeName(base.company_id)} · <code>{base.field_key}</code>
        </p>
      ) : null}
      <div className="flex flex-col gap-1">
        <label htmlFor="cfd-label">{t("custom_fields.form.label_id")}</label>
        <Input id="cfd-label" ref={first} maxLength={120} autoComplete="off" value={form.label_id} onChange={(e) => set("label_id", e.target.value)} {...aria("label")} />
        {problem("label")}
      </div>
      <div className="flex flex-col gap-1">
        <label htmlFor="cfd-label-en">{t("custom_fields.form.label_en")}</label>
        <Input id="cfd-label-en" maxLength={120} autoComplete="off" value={form.label_en} onChange={(e) => set("label_en", e.target.value)} aria-describedby="cfd-label-en-hint" />
        <span id="cfd-label-en-hint" className="text-muted">
          {t("custom_fields.form.label_en_hint")}
        </span>
      </div>
      {base ? null : (
        <>
          <div className="flex flex-col gap-1">
            <label htmlFor="cfd-key">{t("custom_fields.form.key")}</label>
            <Input
              id="cfd-key"
              className="font-mono"
              maxLength={40}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              value={fieldKey}
              onChange={(e) => setTypedKey(e.target.value)}
              {...aria("field_key", "cfd-key-hint")}
            />
            <span id="cfd-key-hint" className="text-muted">
              {t("custom_fields.form.key_hint")}
            </span>
            {problem("field_key")}
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="cfd-type">{t("custom_fields.col.type")}</label>
            <Select
              id="cfd-type"
              value={type}
              onChange={(e) => {
                const next = e.target.value as CustomType;
                setErrors({});
                setForm((p) => ({ ...p, field_type: next, ...(next === "file" ? { required: false, filterable: false } : {}) }));
              }}
              aria-describedby="cfd-type-hint"
            >
              {FIELD_TYPES.map((x) => (
                <option key={x} value={x}>
                  {t(`custom_fields.type.${x}`)}
                </option>
              ))}
            </Select>
            <span id="cfd-type-hint" className="text-muted">
              {t("custom_fields.form.type_hint")}
            </span>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="cfd-place">{t("custom_fields.col.place")}</label>
            <Select id="cfd-place" value={place} onChange={(e) => setPlace(e.target.value)}>
              {places.map((p) => (
                <option key={p.id ?? ""} value={p.id ?? ""}>
                  {p.name}
                </option>
              ))}
            </Select>
          </div>
        </>
      )}
      {isChoice(type) ? (
        <div className="flex flex-col gap-1">
          <OptionsEditor value={form.options} onChange={(o) => set("options", o)} describedBy="cfd-options-hint cfd-options-err" invalid={Boolean(errors.options)} />
          <span id="cfd-options-hint" className="text-muted">
            {t("custom_fields.options.hint")}
          </span>
          {problem("options")}
        </div>
      ) : null}
      {type === "relation" ? (
        <div className="flex flex-col gap-1">
          <label htmlFor="cfd-target">{t("custom_fields.form.target")}</label>
          <Select id="cfd-target" value={form.target_model} onChange={(e) => set("target_model", e.target.value)} {...aria("target_model")}>
            <option value="">{t("custom_fields.form.choose")}</option>
            {[...new Set([...targets, ...(form.target_model ? [form.target_model] : [])])].map((m) => (
              <option key={m} value={m}>
                {t(`model.${m}`)}
              </option>
            ))}
          </Select>
          {problem("target_model")}
        </div>
      ) : null}
      {type === "text" ? (
        <div className="flex flex-col gap-1">
          <label htmlFor="cfd-max-length">{t("custom_fields.form.max_length")}</label>
          <Input id="cfd-max-length" inputMode="numeric" value={form.max_length} onChange={(e) => set("max_length", e.target.value)} {...aria("max_length")} />
          {problem("max_length")}
        </div>
      ) : null}
      {type === "money" ? (
        <div className="flex flex-col gap-1">
          <label htmlFor="cfd-currency">{t("custom_fields.form.currency")}</label>
          <Input id="cfd-currency" maxLength={3} autoComplete="off" placeholder="IDR" value={form.currency} onChange={(e) => set("currency", e.target.value)} {...aria("currency", "cfd-currency-hint")} />
          <span id="cfd-currency-hint" className="text-muted">
            {t("custom_fields.form.currency_hint")}
          </span>
          {problem("currency")}
        </div>
      ) : null}
      {hasScale(type) ? (
        <div className="flex flex-col gap-1">
          <label htmlFor="cfd-scale">{t("custom_fields.form.scale")}</label>
          <Input id="cfd-scale" inputMode="numeric" value={form.scale} onChange={(e) => set("scale", e.target.value)} {...aria("scale")} />
          {problem("scale")}
        </div>
      ) : null}
      {hasLimits(type) ? (
        <div className="flex flex-col gap-1">
          <div className="flex flex-wrap gap-3">
            {(["min", "max"] as const).map((k) => (
              <div key={k} className="flex min-w-0 flex-1 basis-40 flex-col gap-1">
                <label htmlFor={`cfd-${k}`}>{t(`custom_fields.form.${k}`)}</label>
                <NumberInput id={`cfd-${k}`} value={form[k]} onChange={(v) => set(k, v)} {...aria("limits")} />
              </div>
            ))}
          </div>
          {problem("limits")}
        </div>
      ) : null}
      {(["help_id", "help_en"] as const).map((k) => (
        <div key={k} className="flex flex-col gap-1">
          <label htmlFor={`cfd-${k}`}>{t(`custom_fields.form.${k}`)}</label>
          <Input id={`cfd-${k}`} maxLength={500} autoComplete="off" value={form[k]} onChange={(e) => set(k, e.target.value)} />
        </div>
      ))}
      {type === "file" ? null : (
        <>
          {check("required", t("custom_fields.form.required_hint"))}
          {check("filterable")}
        </>
      )}
      {check("personal", t(`custom_fields.form.personal_hint${base ? (base.personal ? "_locked" : "_late") : ""}`), base?.personal)}
      <RoleLimit
        legend={t("custom_fields.roles.visible")}
        toggle={t("custom_fields.roles.visible_toggle")}
        hint={t("custom_fields.roles.visible_hint")}
        roles={roles}
        value={form.visible}
        onChange={(v) => set("visible", v)}
      />
      <RoleLimit
        legend={t("custom_fields.roles.editable")}
        toggle={t("custom_fields.roles.editable_toggle")}
        hint={t("custom_fields.roles.editable_hint")}
        roles={roles}
        value={form.editable}
        onChange={(v) => set("editable", v)}
      />
      <div className="flex flex-col gap-1">
        <label htmlFor="cfd-order">{t("custom_fields.form.sort_order")}</label>
        <Input id="cfd-order" inputMode="numeric" value={form.sort_order} onChange={(e) => set("sort_order", e.target.value)} {...aria("sort_order", "cfd-order-hint")} />
        <span id="cfd-order-hint" className="text-muted">
          {t("custom_fields.form.sort_order_hint")}
        </span>
        {problem("sort_order")}
      </div>
      {base ? check("active", t("custom_fields.form.active_hint")) : null}
      {conflict ? (
        <div role="alert" className="flex flex-col items-start gap-2 text-danger">
          <p>{t("custom_fields.conflict")}</p>
          <Button variant="secondary" disabled={busy} onClick={() => void reload()}>
            {t("custom_fields.reload")}
          </Button>
        </div>
      ) : null}
      {reloaded ? <p role="status">{t("custom_fields.reloaded")}</p> : null}
      {failure ? (
        <p role="alert" className="text-danger">
          {failure}
        </p>
      ) : null}
      {Object.keys(errors).length > 0 ? (
        <p role="alert" className="text-danger">
          {t("custom_fields.err.summary")}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={busy || conflict}>
          {t("common.save")}
        </Button>
        <Button variant="secondary" disabled={busy} onClick={onCancel}>
          {t("common.cancel")}
        </Button>
      </div>
    </form>
  );
}
