import { ApiError } from "@erp/api-client";
import { Button, Input, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { createOrgApi, maskNpwp } from "../org/api";
import { CompanyLogo } from "../org/CompanyLogo";
import { useDebouncedValue } from "../org/useDebouncedValue";
import type { CompanyPatch, CompanyRow } from "../org/api";
import { isForbidden } from "../recycle/api";
import { DeleteDialog } from "../org/DeleteDialog";

const PAGE_SIZE = 50;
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

/**
 * Perusahaan (CORE-ORG-01..04). Izin per-tombol tidak diketahui web: form selalu tersedia,
 * 403/409/422 dari backend (otoritatif) ditampilkan dengan aman. `settings` di luar cakupan.
 */
export default function Companies() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const { reload } = useCompany();
  const api = useMemo(() => createOrgApi(client), [client]);
  const [deleting, setDeleting] = useState<CompanyRow | null>(null);
  const [items, setItems] = useState<CompanyRow[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const lastPage = useRef(1);
  const seq = useRef(0);
  const [search, setSearch] = useState("");
  const q = useDebouncedValue(search.trim());

  const [editing, setEditing] = useState<CompanyRow | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      lastPage.current = nextPage;
      try {
        const res = await api.companies(nextPage, PAGE_SIZE, q);
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setState("ok");
      } catch (e) {
        if (mine !== seq.current) return;
        setState(isForbidden(e) ? "forbidden" : "error");
        setItems((prev) => prev ?? []);
      }
    },
    [api, q],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(1);
  }, [load]);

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
      setSaved(true);
      startEditKeepSaved();
      await load(1);
      reload();
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) setFormError(t("companies.forbidden_write"));
      else if (err instanceof ApiError && err.status === 422) {
        const byField: Partial<Record<FieldKey, string>> = {};
        for (const fe of err.fieldErrors) {
          const k = fe.loc[fe.loc.length - 1] as FieldKey;
          if (FIELDS.includes(k)) byField[k] = t("companies.err.invalid_field");
        }
        setErrors(byField);
        if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
      } else {
        setFormError(errorMessage(err));
        // Versi basi: segarkan daftar agar "Ubah" berikutnya memakai versi terbaru.
        if (editing && err instanceof ApiError && (err.status === 409 || err.status === 412)) void load(1);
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

  // Versi basi dari aksi logo: ambil baris terbaru agar percobaan ulang tak konflik lagi. Field yang
  // belum disentuh pengguna mengikuti nilai terbaru, supaya Simpan tak menimpa perubahan orang lain.
  const refreshEditing = async (old: CompanyRow) => {
    void load(1);
    let row: CompanyRow;
    try {
      row = await api.company(old.id);
    } catch {
      return; // pesan konflik sudah tampil; daftar yang dimuat ulang tetap bisa dipakai
    }
    if (editingId.current !== row.id) return;
    const before = fromRow(old);
    const after = fromRow(row);
    setEditing(row);
    setForm((prev) => Object.fromEntries(FIELDS.map((k) => [k, prev[k] === before[k] ? after[k] : prev[k]])) as unknown as FormState);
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

      <div className="my-3 flex max-w-xl flex-col gap-1">
        <label htmlFor="co-search">{t("companies.search")}</label>
        <Input id="co-search" type="search" maxLength={100} autoComplete="off" value={search} onChange={(e) => setSearch(e.target.value)} />
      </div>

      {state === "error" ? (
        <div role="alert" className="my-2 flex items-center gap-2 text-danger">
          {t("companies.error")}
          <Button variant="secondary" onClick={() => void load(lastPage.current)}>
            {t("companies.retry")}
          </Button>
        </div>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("companies.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : <p role="status" className="text-muted">{t(q ? "companies.empty_filtered" : "companies.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("companies.col.code")}</Th>
              <Th>{t("companies.col.name")}</Th>
              <Th>{t("companies.col.npwp")}</Th>
              <Th>{t("companies.col.currency")}</Th>
              <Th>{t("companies.col.timezone")}</Th>
              <Th>{t("companies.col.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((c) => (
              <tr key={c.id}>
                <Td>{c.code}</Td>
                <Td>{c.legal_name}</Td>
                <Td className="tabular-nums">{maskNpwp(c.npwp)}</Td>
                <Td>{c.functional_currency}</Td>
                <Td>{c.timezone}</Td>
                <Td>
                  <Button variant="secondary" aria-label={t("companies.edit_row", { name: c.legal_name })} onClick={() => startEdit(c)}>
                    {t("companies.edit")}
                  </Button>
                  <Button variant="ghost" className="ml-2" aria-label={`${t("org.delete")} ${c.code}`} onClick={() => setDeleting(c)}>
                    {t("org.delete")}
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {hasMore && state !== "forbidden" ? (
        <Button className="mt-3" variant="secondary" onClick={() => void load(page + 1)}>
          {t("companies.load_more")}
        </Button>
      ) : null}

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
              setItems((prev) => prev?.map((c) => (c.id === row.id ? row : c)) ?? prev);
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
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={() => void load(1)}
        onConfirm={async () => {
          if (!deleting) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = items?.find((x) => x.id === deleting.id) ?? deleting;
          await api.remove(row);
          if (editing?.id === deleting.id) startEdit(null);
          await load(1);
          reload(); // pemilih company: company aktif yang dihapus diganti company pertama
        }}
      />
    </div>
  );
}
