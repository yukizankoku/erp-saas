import { ApiError } from "@erp/api-client";
import { Button, Input, Select } from "@erp/ui";
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { Branch } from "../org/api";
import { useDebouncedValue } from "../org/useDebouncedValue";
import { DOC_TYPE_RE, RESET_PERIODS, missingResetToken } from "./api";
import type { NumberingApi, ResetPeriod, Series, SeriesUpdate } from "./api";

type FieldKey = "doc_type" | "branch_id" | "pattern" | "reset_period";
const TOKENS = ["COMPANY", "BRANCH", "YYYY", "YY", "MM", "DD", "SEQ:n"] as const;
const EDITABLE = ["pattern", "reset_period", "gapless", "active"] as const;
const BLANK = { doc_type: "", branch_id: "", pattern: "", reset_period: "never" as ResetPeriod, gapless: true, active: true };
type Values = typeof BLANK;

const valuesOf = (s: Series): Values => ({
  doc_type: s.doc_type,
  branch_id: s.branch_id ?? "",
  pattern: s.pattern,
  reset_period: s.reset_period,
  gapless: s.gapless,
  active: s.active,
});

interface Props {
  api: NumberingApi;
  companyId: string;
  companyName: string;
  branches: Branch[];
  branchLabel: (id: string | null) => string;
  /** Seri yang diubah (versi terakhir yang diketahui halaman); null = form buat baru. */
  editing: Series | null;
  onSaved: (updated: Series | null) => void;
  onCancel: () => void;
  onReloaded: (fresh: Series) => void;
  /** Ada isian yang belum disimpan (halaman meminta konfirmasi sebelum mengganti form). */
  onDirtyChange: (dirty: boolean) => void;
}

export function SeriesForm({ api, companyId, companyName, branches, branchLabel, editing, onSaved, onCancel, onReloaded, onDirtyChange }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [base, setBase] = useState(editing);
  const [form, setForm] = useState<Values>(editing ? valuesOf(editing) : BLANK);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [reloaded, setReloaded] = useState(false);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  // Versi baru dari luar (mis. aktif/nonaktif dari daftar): isian yang belum disentuh ikut versi baru.
  if (editing && base && editing.version > base.version) {
    const before = valuesOf(base);
    const after = valuesOf(editing);
    const merged = { ...form };
    for (const k of EDITABLE) if (form[k] === before[k]) Object.assign(merged, { [k]: after[k] });
    setBase(editing);
    setForm(merged);
  }

  const [docTypes, setDocTypes] = useState<string[]>([]);
  useEffect(() => {
    if (editing) return;
    let alive = true;
    api.docTypes(companyId).then((d) => alive && setDocTypes(d), () => undefined); // hanya saran
    return () => {
      alive = false;
    };
  }, [api, companyId, editing]);

  useEffect(() => {
    if (editing) document.getElementById("num-pattern")?.focus();
    // hanya saat form dibuka (komponen di-remount per seri lewat `key`)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const initial = base ? valuesOf(base) : BLANK;
  const dirty = (Object.keys(initial) as (keyof Values)[]).some((k) => form[k] !== initial[k]);
  useEffect(() => {
    onDirtyChange(dirty);
    return () => onDirtyChange(false);
  }, [dirty, onDirtyChange]);

  const set = <K extends keyof Values>(k: K, v: Values[K]) => {
    setForm((p) => ({ ...p, [k]: v }));
    setErrors((p) => ({ ...p, [k]: undefined, ...(k === "reset_period" ? { pattern: undefined } : {}) }));
    setSaved(false);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaved(false);
    setFormError(null);
    setConflict(false);
    setReloaded(false);
    const next: Partial<Record<FieldKey, string>> = {};
    if (!base && !DOC_TYPE_RE.test(form.doc_type)) next.doc_type = t("numbering.err.doc_type");
    const missing = missingResetToken(form.pattern, form.reset_period);
    if (!form.pattern) next.pattern = t("numbering.err.required");
    else if (missing) next.pattern = t(`numbering.err.reset_${missing}`);
    setErrors(next);
    if (Object.keys(next).length > 0) return;

    let patch: SeriesUpdate = {};
    if (base) {
      const before = valuesOf(base);
      for (const k of EDITABLE) if (form[k] !== before[k]) patch = { ...patch, [k]: form[k] };
      if (Object.keys(patch).length === 0) {
        setFormError(t("numbering.no_changes"));
        return;
      }
    }
    setBusy(true);
    try {
      if (base) {
        onSaved(await api.update(base, patch));
      } else {
        await api.create({ company_id: companyId, ...form, branch_id: form.branch_id || null });
        setForm(BLANK);
        onSaved(null);
      }
      setSaved(true);
    } catch (err) {
      showError(err);
    } finally {
      setBusy(false);
    }
  };

  const showError = (err: unknown) => {
    if (!(err instanceof ApiError)) return setFormError(errorMessage(err));
    if (err.code === "record.version_conflict") return setConflict(true);
    if (err.code === "numbering.series_exists") return base ? setFormError(t("numbering.err.series_exists")) : setErrors({ doc_type: t("numbering.err.series_exists") });
    if (err.code === "numbering.invalid_pattern" || err.code === "numbering.pattern_reused") return setErrors({ pattern: errorMessage(err) });
    if (err.code === "numbering.reset_period_locked") return setErrors({ reset_period: t("numbering.err.reset_locked") });
    if (err.code === "record.reference_invalid" && form.branch_id && !base) return setErrors({ branch_id: errorMessage(err) });
    if (err.code === "scope.denied") return setFormError(t(form.branch_id ? "numbering.err.scope_branch" : "numbering.err.scope_company"));
    if (isForbidden(err)) return setFormError(t("numbering.forbidden_write"));
    if (err.status === 422) {
      const byField: Partial<Record<FieldKey, string>> = {};
      for (const fe of err.fieldErrors) {
        const k = fe.loc[fe.loc.length - 1];
        if (k === "doc_type" || k === "branch_id" || k === "pattern" || k === "reset_period") byField[k] = t("numbering.err.invalid_field");
      }
      if (Object.keys(byField).length > 0) return setErrors(byField);
    }
    setFormError(errorMessage(err));
  };

  /** Muat versi server terbaru; isian yang sudah diubah user dipertahankan. */
  const reload = async () => {
    if (!base) return;
    setBusy(true);
    try {
      const fresh = await api.get(companyId, base.id);
      setConflict(false);
      setFormError(null);
      setReloaded(true);
      onReloaded(fresh); // `editing` berganti → penggabungan di atas
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const err = (k: FieldKey) =>
    errors[k] ? (
      <span id={`num-${k}-err`} className="text-danger">
        {errors[k]}
      </span>
    ) : null;
  const inv = (k: FieldKey, hint?: string) => ({
    "aria-invalid": errors[k] ? true : undefined,
    "aria-describedby": [hint, errors[k] ? `num-${k}-err` : ""].filter(Boolean).join(" ") || undefined,
  });
  const serverSummary = base
    ? t("numbering.server_values", {
        pattern: base.pattern,
        reset: t(`numbering.reset.${base.reset_period}`),
        gapless: t(base.gapless ? "numbering.yes" : "numbering.no"),
        status: t(base.active ? "numbering.status.active" : "numbering.status.inactive"),
      })
    : "";

  return (
    <form className="mt-6 flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="num-form-title">
      <h2 id="num-form-title" className="text-lg font-semibold">
        {t(base ? "numbering.form.edit_title" : "numbering.form.title")}
      </h2>
      {base ? (
        <p className="break-words text-muted">
          {base.doc_type} · {companyName} · {branchLabel(base.branch_id)}
          {base.device_id ? ` · ${t("numbering.device", { id: base.device_id })}` : ""}
        </p>
      ) : (
        <>
          <div className="flex flex-col gap-1">
            <label htmlFor="num-company">{t("numbering.col.company")}</label>
            <Input id="num-company" readOnly value={companyName} aria-describedby="num-company-hint" />
            <span id="num-company-hint" className="text-muted">
              {t("numbering.form.company_hint")}
            </span>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="num-branch_id">{t("numbering.col.branch")}</label>
            <Select id="num-branch_id" value={form.branch_id} onChange={(e) => set("branch_id", e.target.value)} {...inv("branch_id")}>
              <option value="">{t("numbering.all_branches")}</option>
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.code} — {b.name}
                </option>
              ))}
            </Select>
            {err("branch_id")}
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="num-doc_type">{t("numbering.col.doc_type")}</label>
            <Input
              id="num-doc_type"
              maxLength={64}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              list="num-doc-types"
              value={form.doc_type}
              onChange={(e) => set("doc_type", e.target.value)}
              {...inv("doc_type", "num-doc_type-hint")}
            />
            <datalist id="num-doc-types">
              {docTypes.map((d) => (
                <option key={d} value={d}>
                  {t(`model.${d}`)}
                </option>
              ))}
            </datalist>
            <span id="num-doc_type-hint" className="text-muted">
              {t("numbering.form.doc_type_hint")}
            </span>
            {err("doc_type")}
          </div>
        </>
      )}
      <div className="flex flex-col gap-1">
        <label htmlFor="num-pattern">{t("numbering.col.pattern")}</label>
        <Input
          id="num-pattern"
          className="font-mono"
          maxLength={100}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="INV/{YYYY}/{MM}/{SEQ:4}"
          value={form.pattern}
          onChange={(e) => set("pattern", e.target.value)}
          {...inv("pattern", "num-help")}
        />
        {err("pattern")}
        <div id="num-help" className="text-muted">
          <p>{t("numbering.help.intro")}</p>
          <ul className="my-1 list-disc pl-5">
            {TOKENS.map((tk) => (
              <li key={tk}>
                <code>{`{${tk}}`}</code> — {t(`numbering.help.token.${tk === "SEQ:n" ? "SEQ" : tk}`)}
              </li>
            ))}
          </ul>
          <p>{t("numbering.help.reset_rule")}</p>
        </div>
      </div>
      <div className="flex flex-col gap-1">
        <label htmlFor="num-reset_period">{t("numbering.col.reset")}</label>
        <Select id="num-reset_period" value={form.reset_period} onChange={(e) => set("reset_period", e.target.value as ResetPeriod)} {...inv("reset_period")}>
          {RESET_PERIODS.map((r) => (
            <option key={r} value={r}>
              {t(`numbering.reset.${r}`)}
            </option>
          ))}
        </Select>
        {err("reset_period")}
      </div>
      <Preview api={api} companyId={companyId} branchId={form.branch_id} pattern={form.pattern} reset={form.reset_period} />
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" checked={form.gapless} onChange={(e) => set("gapless", e.target.checked)} />
        <span>{t("numbering.form.gapless")}</span>
      </label>
      {base ? (
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" checked={form.active} onChange={(e) => set("active", e.target.checked)} />
          <span>{t("numbering.form.active")}</span>
        </label>
      ) : null}
      {conflict ? (
        <div role="alert" className="flex flex-col items-start gap-2 text-danger">
          <p>{t("numbering.conflict")}</p>
          <Button variant="secondary" disabled={busy} onClick={() => void reload()}>
            {t("numbering.reload")}
          </Button>
        </div>
      ) : null}
      {reloaded ? (
        <p role="status" className="break-words">
          {t("numbering.reloaded")} {serverSummary}
        </p>
      ) : null}
      {formError ? (
        <p role="alert" className="text-danger">
          {formError}
        </p>
      ) : null}
      {saved ? (
        <p role="status" className="text-success">
          {t("numbering.saved")}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={busy || conflict}>
          {t("common.save")}
        </Button>
        {base ? (
          <Button variant="secondary" onClick={onCancel}>
            {t("common.cancel")}
          </Button>
        ) : null}
      </div>
    </form>
  );
}

/** Contoh nomor dari server (debounce). Hasil diikat ke input-nya sehingga respons basi diabaikan. */
function Preview({ api, companyId, branchId, pattern, reset }: { api: NumberingApi; companyId: string; branchId: string; pattern: string; reset: ResetPeriod }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const key = JSON.stringify([pattern, reset, branchId]);
  const debounced = useDebouncedValue(key);
  const latest = useRef("");
  const [result, setResult] = useState<{ key: string; sample?: string; error?: unknown } | null>(null);

  useEffect(() => {
    const [p, r, b] = JSON.parse(debounced) as [string, ResetPeriod, string];
    latest.current = debounced;
    if (!p) return;
    const done = (next: { sample?: string; error?: unknown }) => {
      if (latest.current === debounced) setResult({ key: debounced, ...next });
    };
    api.preview({ company_id: companyId, branch_id: b || null, pattern: p, reset_period: r }).then(
      (sample) => done({ sample }),
      (error: unknown) => done({ error }),
    );
  }, [api, companyId, debounced]);

  const current = pattern && result?.key === key ? result : null;
  const code = current?.error instanceof ApiError ? current.error.code : null;
  const message = () => {
    if (code === "numbering.context_invalid" && pattern.includes("{BRANCH}") && !branchId) return t("numbering.preview.needs_branch");
    if (code === "request.invalid") return t("errors.numbering.invalid_pattern");
    return errorMessage(current?.error);
  };

  return (
    <div aria-live="polite" className="rounded-md border border-border bg-surface-2 p-3">
      <span className="font-semibold">{t("numbering.preview.label")} </span>
      {!pattern ? (
        <span className="text-muted">{t("numbering.preview.empty")}</span>
      ) : !current ? (
        <span className="text-muted">{t("page.loading")}</span>
      ) : current.sample !== undefined ? (
        <output className="break-all font-mono">{current.sample}</output>
      ) : (
        <span className="text-danger">{message()}</span>
      )}
    </div>
  );
}
