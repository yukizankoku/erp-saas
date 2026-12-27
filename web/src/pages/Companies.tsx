import { ApiError } from "@erp/api-client";
import { Button, Input, Select } from "@erp/ui";
import { useCallback, useMemo, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { createOrgApi, maskNpwp } from "../org/api";
import { CompanyLogo } from "../org/CompanyLogo";
import type { CompanyPatch, CompanyRow } from "../org/api";
import { DeleteDialog } from "../org/DeleteDialog";
import { allowAll, useOrgList } from "../org/useOrgList";
import { ListView } from "../records/ListView";
import { rebase } from "../records/meta";
import type { ModelMeta, Row } from "../records/meta";
import { useModelMeta } from "../records/useModelMeta";

const COLUMNS = ["code", "legal_name", "npwp", "functional_currency", "timezone"];
type FieldKey = "code" | "legal_name" | "npwp" | "address" | "functional_currency" | "timezone" | "default_language" | "fiscal_year_start_month";
const FIELDS: FieldKey[] = ["code", "legal_name", "npwp", "address", "functional_currency", "timezone", "default_language", "fiscal_year_start_month"];
const MONTHS = Array.from({ length: 12 }, (_, i) => i + 1);

interface FormState {
  code: string;
  legal_name: string;
  npwp: string;
  address: string;
  functional_currency: string;
  timezone: string;
  default_language: "id" | "en";
  fiscal_year_start_month: string;
}
const EMPTY: FormState = {
  code: "",
  legal_name: "",
  npwp: "",
  address: "",
  functional_currency: "IDR",
  timezone: "Asia/Jakarta",
  default_language: "id",
  fiscal_year_start_month: "1",
};
// NPWP tidak diisi ulang saat ubah (disamarkan); kosong = tidak diubah.
const fromRow = (c: CompanyRow): FormState => ({
  code: c.code,
  legal_name: c.legal_name,
  npwp: "",
  address: c.address,
  functional_currency: c.functional_currency,
  timezone: c.timezone,
  default_language: c.default_language === "en" ? "en" : "id",
  fiscal_year_start_month: String(c.fiscal_year_start_month),
});

interface ListProps {
  meta: ModelMeta;
  companyId: string;
  reloadKey: number;
  onRows: (rows: Row[]) => void;
  rowActions?: (row: Row) => ReactNode;
}

/** Daftar generik dari metadata; NPWP disamarkan sebelum masuk ke list. */
function CompanyList({ meta, companyId, reloadKey, onRows, rowActions }: ListProps) {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const { model, dataSource } = useOrgList(client, meta, companyId, COLUMNS);
  const masked = useMemo(
    () => ({
      ...dataSource,
      async fetchPage(q: Parameters<typeof dataSource.fetchPage>[0]) {
        const res = await dataSource.fetchPage(q);
        return { ...res, rows: res.rows.map((r) => ({ ...r, npwp: maskNpwp(r.npwp as string | null) })) };
      },
    }),
    [dataSource],
  );
  return (
    <ListView
      model={model}
      dataSource={masked}
      can={allowAll}
      selectable={false}
      rowActions={rowActions}
      reloadKey={reloadKey}
      onRows={onRows}
      companyId={companyId}
      messages={{
        search: t("companies.search"),
        empty: t("companies.empty"),
        emptyFiltered: t("companies.empty_filtered"),
        error: t("companies.error"),
        forbidden: t("companies.forbidden"),
      }}
    />
  );
}

/**
 * Perusahaan (CORE-ORG-01..04). Tombol mengikuti `actions` dari metadata; backend tetap otoritatif.
 * `settings` di luar cakupan.
 */
export default function Companies() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const { reload, companyId = "" } = useCompany();
  const api = useMemo(() => createOrgApi(client), [client]);
  const [deleting, setDeleting] = useState<CompanyRow | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const reloadList = () => setReloadKey((n) => n + 1);
  const rows = useRef<Row[]>([]);
  const onRows = useCallback((next: Row[]) => {
    rows.current = next;
  }, []);
  const { meta: loaded, error: metaError, retry } = useModelMeta("org.company", companyId);
  // Metadata lama dipertahankan saat company berganti (mis. setelah company pertama dibuat) agar form tak hilang.
  const [kept, setKept] = useState<ModelMeta | null>(null);
  if (loaded && loaded !== kept) setKept(loaded);
  const meta = metaError ? null : kept;
  const canCreate = meta?.actions?.create === true;
  const canEdit = meta?.actions?.edit === true;
  const canDelete = meta?.actions?.delete === true;

  const [editing, setEditing] = useState<CompanyRow | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  const setF = (k: FieldKey) => (e: { target: { value: string } }) => setForm((p) => ({ ...p, [k]: e.target.value }));
  const editingId = useRef<string | null>(null);
  const startEdit = (c: CompanyRow | null) => {
    editingId.current = c?.id ?? null;
    setEditing(c);
    setForm(c ? fromRow(c) : EMPTY);
    setErrors({});
    setFormError(null);
    setSaved(false);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaved(false);
    setFormError(null);
    const v = { ...form, code: form.code.trim(), legal_name: form.legal_name.trim(), npwp: form.npwp.trim(), address: form.address.trim(), timezone: form.timezone.trim() };
    const next: Partial<Record<FieldKey, string>> = {};
    if (!v.code) next.code = t("companies.err.required");
    if (!v.legal_name) next.legal_name = t("companies.err.required");
    if (!/^[A-Z]{3}$/.test(v.functional_currency)) next.functional_currency = t("companies.err.currency");
    if (!v.timezone) next.timezone = t("companies.err.required");
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    const body = {
      code: v.code,
      legal_name: v.legal_name,
      address: v.address,
      functional_currency: v.functional_currency,
      timezone: v.timezone,
      default_language: v.default_language,
      fiscal_year_start_month: Number(v.fiscal_year_start_month),
    };
    const target = editing?.id ?? null;
    setBusy(true);
    try {
      if (editing) {
        const patch: Record<string, unknown> = {};
        const cur = fromRow(editing);
        for (const [k, val] of Object.entries(body)) if (val !== (k === "fiscal_year_start_month" ? editing.fiscal_year_start_month : cur[k as keyof FormState])) patch[k] = val;
        if (v.npwp) patch.npwp = v.npwp;
        if (Object.keys(patch).length === 0) {
          setFormError(t("companies.err.no_change"));
          return;
        }
        await api.update(editing.id, editing.version, patch as CompanyPatch);
      } else {
        await api.create({ ...body, npwp: v.npwp || null });
      }
      reloadList();
      reload();
      if (editingId.current !== target) return;
      setSaved(true);
      startEditKeepSaved();
    } catch (err) {
      if (editingId.current !== target) return;
      if (isForbidden(err)) setFormError(t("companies.forbidden_write"));
      else if (editing && err instanceof ApiError && (err.code === "record.version_conflict" || err.status === 412)) {
        const refreshed = await refreshEditing(editing);
        if (editingId.current === target) setFormError(refreshed ? t("records.form.conflict") : errorMessage(err));
      } else if (err instanceof ApiError && err.status === 422) {
        const byField: Partial<Record<FieldKey, string>> = {};
        for (const fe of err.fieldErrors) {
          const k = fe.loc[fe.loc.length - 1] as FieldKey;
          if (FIELDS.includes(k)) byField[k] = t("companies.err.invalid_field");
        }
        setErrors(byField);
        if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
      } else {
        setFormError(errorMessage(err));
      }
    } finally {
      setBusy(false);
    }
  };
  // Setelah sukses: form kembali ke mode tambah (versi lama sudah basi), pesan sukses tetap tampil.
  const startEditKeepSaved = () => {
    editingId.current = null;
    setEditing(null);
    setForm(EMPTY);
    setErrors({});
  };

  // Versi basi: ambil baris terbaru agar percobaan ulang tak konflik lagi. Field yang belum disentuh
  // pengguna mengikuti nilai terbaru, supaya Simpan tak menimpa perubahan orang lain.
  const refreshEditing = async (old: CompanyRow): Promise<boolean> => {
    reloadList();
    let row: CompanyRow;
    try {
      row = await api.company(old.id);
    } catch {
      return false; // pesan konflik sudah tampil; daftar yang dimuat ulang tetap bisa dipakai
    }
    if (editingId.current !== row.id) return false;
    setEditing(row);
    setForm((prev) => rebase(prev, fromRow(old), fromRow(row)));
    return true;
  };

  const fieldErr = (k: FieldKey) =>
    errors[k] ? (
      <span id={`co-form-${k}-err`} className="text-danger">
        {errors[k]}
      </span>
    ) : null;
  const inv = (k: FieldKey) => ({ "aria-invalid": errors[k] ? true : undefined, "aria-describedby": errors[k] ? `co-form-${k}-err` : undefined });
  const field = (k: FieldKey, label: string, extra?: { hint?: string; mono?: boolean }) => (
    <div className="flex flex-col gap-1">
      <label htmlFor={`co-form-${k}`}>{label}</label>
      <Input
        id={`co-form-${k}`}
        value={form[k]}
        onChange={setF(k)}
        autoComplete="off"
        {...inv(k)}
        {...(k === "npwp" && editing ? { "aria-describedby": [errors[k] ? `co-form-${k}-err` : "", "co-form-npwp-hint"].filter(Boolean).join(" ") } : {})}
      />
      {k === "npwp" && editing ? (
        <span id="co-form-npwp-hint" className="text-muted">
          {extra?.hint}
        </span>
      ) : null}
      {fieldErr(k)}
    </div>
  );

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("companies.title")}</h1>
      <p className="text-muted">{t("companies.intro")}</p>

      <div className="my-3">
        {meta ? (
          <CompanyList
            meta={meta}
            companyId={companyId}
            reloadKey={reloadKey}
            onRows={onRows}
            rowActions={
              canEdit || canDelete
                ? (row) => {
                    const c = row as unknown as CompanyRow;
                    return (
                      <>
                        {canEdit && (
                          <Button variant="secondary" aria-label={t("companies.edit_row", { name: c.legal_name })} onClick={() => startEdit(c)}>
                            {t("companies.edit")}
                          </Button>
                        )}
                        {canDelete && (
                          <Button variant="ghost" className="ml-2" aria-label={`${t("org.delete")} ${c.code}`} onClick={() => setDeleting(c)}>
                            {t("org.delete")}
                          </Button>
                        )}
                      </>
                    );
                  }
                : undefined
            }
          />
        ) : !metaError ? (
          <p role="status" className="text-muted">
            {t("page.loading")}
          </p>
        ) : isForbidden(metaError) || (metaError instanceof ApiError && metaError.code === "meta.model_unknown") ? (
          <p role="alert" className="text-danger">
            {t("companies.forbidden")}
          </p>
        ) : (
          <div role="alert" className="flex items-center gap-2 text-danger">
            {t("companies.error")}
            <Button variant="secondary" onClick={retry}>
              {t("companies.retry")}
            </Button>
          </div>
        )}
      </div>

      {(editing ? canEdit : canCreate) && (
      <form className="mt-6 flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="co-form-title">
        <h2 id="co-form-title" className="text-lg font-semibold">
          {editing ? t("companies.form.edit") : t("companies.form.create")}
        </h2>
        {field("code", t("companies.form.code"))}
        {field("legal_name", t("companies.form.legal_name"))}
        {field("npwp", t("companies.form.npwp"), { hint: t("companies.form.npwp_keep") })}
        {field("address", t("companies.form.address"))}
        {field("functional_currency", t("companies.form.functional_currency"))}
        {field("timezone", t("companies.form.timezone"))}
        <div className="flex flex-col gap-1">
          <label htmlFor="co-form-default_language">{t("companies.form.default_language")}</label>
          <Select id="co-form-default_language" value={form.default_language} onChange={setF("default_language")} {...inv("default_language")}>
            <option value="id">{t("companies.form.lang.id")}</option>
            <option value="en">{t("companies.form.lang.en")}</option>
          </Select>
          {fieldErr("default_language")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="co-form-fiscal_year_start_month">{t("companies.form.fiscal_year_start_month")}</label>
          <Select id="co-form-fiscal_year_start_month" value={form.fiscal_year_start_month} onChange={setF("fiscal_year_start_month")} {...inv("fiscal_year_start_month")}>
            {MONTHS.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </Select>
          {fieldErr("fiscal_year_start_month")}
        </div>
        {editing ? (
          <CompanyLogo
            key={editing.id}
            company={editing}
            api={api}
            onChanged={(row) => {
              setEditing((cur) => (cur?.id === row.id ? row : cur));
              reloadList();
            }}
            onStale={() => void refreshEditing(editing)}
          />
        ) : null}
        {formError ? (
          <p role="alert" className="text-danger">
            {formError}
          </p>
        ) : null}
        {saved ? (
          <p role="status" className="text-success">
            {t("companies.form.saved")}
          </p>
        ) : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>
            {t("common.save")}
          </Button>
          {editing ? (
            <Button type="button" variant="secondary" onClick={() => startEdit(null)}>
              {t("common.cancel")}
            </Button>
          ) : null}
        </div>
      </form>
      )}
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={reloadList}
        onConfirm={async () => {
          if (!deleting) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = (rows.current.find((x) => x.id === deleting.id) as unknown as CompanyRow | undefined) ?? deleting;
          await api.remove(row);
          if (editing?.id === deleting.id) startEdit(null);
          reloadList();
          reload(); // pemilih company: company aktif yang dihapus diganti company pertama
        }}
      />
    </div>
  );
}
