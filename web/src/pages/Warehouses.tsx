import { ApiError } from "@erp/api-client";
import { Button, Input, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { createBranchApi, createWarehouseApi, listAllBranches } from "../org/api";
import type { Branch, Warehouse } from "../org/api";
import { useDebouncedValue } from "../org/useDebouncedValue";
import { fieldErrorMap } from "../org/fieldErrors";
import { isForbidden } from "../recycle/api";
import { DeleteDialog } from "../org/DeleteDialog";

const PAGE_SIZE = 50;
type FieldKey = "code" | "name" | "branch_id";
const FIELDS = ["code", "name", "branch_id"] as const;
const BLANK = { code: "", name: "", branch_id: "" };

/** Gudang (CORE-ORG-03): daftar + buat/ubah untuk company aktif; cabang opsional. */
export default function Warehouses() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const { companyId, status: companyStatus } = useCompany();
  const api = useMemo(() => createWarehouseApi(client), [client]);
  const [deleting, setDeleting] = useState<Warehouse | null>(null);
  const branchApi = useMemo(() => createBranchApi(client), [client]);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [items, setItems] = useState<Warehouse[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const seq = useRef(0);
  const lastPage = useRef(1);
  const [search, setSearch] = useState("");
  const [branchFilter, setBranchFilter] = useState("");
  const q = useDebouncedValue(search.trim());

  const [form, setForm] = useState(BLANK);
  const [editing, setEditing] = useState<Warehouse | null>(null);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!companyId) return;
    let alive = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- jangan tampilkan cabang company sebelumnya
    setBranches([]);
    // Tanpa izin lihat cabang (403) dropdown kosong; gudang tetap bisa dikelola tanpa cabang.
    listAllBranches(branchApi, companyId).then(
      (b) => alive && setBranches(b),
      () => alive && setBranches([]),
    );
    return () => {
      alive = false;
    };
  }, [branchApi, companyId]);

  const load = useCallback(
    async (nextPage: number) => {
      if (!companyId) return;
      const mine = ++seq.current;
      lastPage.current = nextPage;
      try {
        const res = await api.list(companyId, nextPage, PAGE_SIZE, { q, branchId: branchFilter });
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
    [api, companyId, q, branchFilter],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setItems(null);
    setEditing(null);
    setForm(BLANK);
    setSearch("");
    setBranchFilter("");
  }, [companyId]);

  // Filter berubah (atau company ganti) → kembali ke halaman 1; daftar lama tetap tampil sampai hasil tiba.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(1);
  }, [load]);

  const branchName = (id: string | null): string => {
    if (!id) return "—";
    const b = branches.find((x) => x.id === id);
    return b ? `${b.code} — ${b.name}` : id.slice(0, 8);
  };
  const setF = (k: FieldKey) => (e: { target: { value: string } }) => setForm((p) => ({ ...p, [k]: e.target.value }));
  const edit = (w: Warehouse) => {
    setEditing(w);
    setForm({ code: w.code, name: w.name, branch_id: w.branch_id ?? "" });
    setErrors({});
    setFormError(null);
    setSaved(false);
  };
  const reset = () => {
    setEditing(null);
    setForm(BLANK);
    setErrors({});
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!companyId) return;
    setSaved(false);
    setFormError(null);
    const next: Partial<Record<FieldKey, string>> = {};
    if (!form.code.trim()) next.code = t("org.warehouse.err.required");
    if (!form.name.trim()) next.name = t("org.warehouse.err.required");
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    const body: { code: string; name: string; branch_id?: string | null } = {
      code: form.code.trim(),
      name: form.name.trim(),
      branch_id: form.branch_id || null,
    };
    // Ubah: kirim branch_id hanya bila berubah (cabang lama yang sudah dihapus tidak memblokir edit lain).
    if (editing && body.branch_id === (editing.branch_id ?? null)) delete body.branch_id;
    setBusy(true);
    try {
      if (editing) await api.update(companyId, editing, body);
      else await api.create(companyId, body);
      setSaved(true);
      reset();
      await load(1);
    } catch (err) {
      const byField = fieldErrorMap(err, FIELDS, t("org.warehouse.err.invalid_field"));
      setErrors(byField);
      if (err instanceof ApiError && err.status === 403) setFormError(t("org.warehouse.forbidden_write"));
      else if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const fieldErr = (k: FieldKey) =>
    errors[k] ? (
      <span id={`wh-form-${k}-err`} className="text-danger">
        {errors[k]}
      </span>
    ) : null;
  const inv = (k: FieldKey) => ({ "aria-invalid": errors[k] ? true : undefined, "aria-describedby": errors[k] ? `wh-form-${k}-err` : undefined });

  if (!companyId) {
    return (
      <div>
        <h1 className="text-xl font-semibold">{t("org.warehouse.title")}</h1>
        <p role="status" className="text-muted">
          {companyStatus === "loading" ? t("page.loading") : t("org.no_company")}
        </p>
      </div>
    );
  }

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("org.warehouse.title")}</h1>
      <p className="text-muted">{t("org.warehouse.intro")}</p>

      <div className="my-3 flex flex-wrap items-end gap-3">
        <div className="flex max-w-xl flex-col gap-1">
          <label htmlFor="wh-search">{t("org.warehouse.search")}</label>
          <Input id="wh-search" type="search" maxLength={100} autoComplete="off" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="wh-filter-branch">{t("org.warehouse.filter.branch")}</label>
          <Select id="wh-filter-branch" value={branchFilter} onChange={(e) => setBranchFilter(e.target.value)}>
            <option value="">{t("org.warehouse.filter.all_branches")}</option>
            {branches.map((b) => (
              <option key={b.id} value={b.id}>
                {b.code} — {b.name}
              </option>
            ))}
          </Select>
        </div>
      </div>

      {state === "error" ? (
        <div role="alert" className="my-2 flex items-center gap-2 text-danger">
          {t("org.warehouse.error")}
          <Button variant="secondary" onClick={() => void load(lastPage.current)}>
            {t("org.retry")}
          </Button>
        </div>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("org.warehouse.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : <p role="status" className="text-muted">{t(q || branchFilter ? "org.warehouse.empty_filtered" : "org.warehouse.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("org.warehouse.col.code")}</Th>
              <Th>{t("org.warehouse.col.name")}</Th>
              <Th>{t("org.warehouse.col.branch")}</Th>
              <Th>{t("org.col.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((w) => (
              <tr key={w.id}>
                <Td>{w.code}</Td>
                <Td>{w.name}</Td>
                <Td>{branchName(w.branch_id)}</Td>
                <Td>
                  <Button variant="secondary" aria-label={`${t("org.edit")} ${w.code}`} onClick={() => edit(w)}>
                    {t("org.edit")}
                  </Button>
                  <Button variant="ghost" className="ml-2" aria-label={`${t("org.delete")} ${w.code}`} onClick={() => setDeleting(w)}>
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
          {t("org.load_more")}
        </Button>
      ) : null}

      <form className="mt-6 flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="wh-form-title">
        <h2 id="wh-form-title" className="text-lg font-semibold">
          {editing ? t("org.warehouse.form.edit_title") : t("org.warehouse.form.title")}
        </h2>
        <div className="flex flex-col gap-1">
          <label htmlFor="wh-form-code">{t("org.warehouse.form.code")}</label>
          <Input id="wh-form-code" maxLength={32} autoComplete="off" value={form.code} onChange={setF("code")} {...inv("code")} />
          {fieldErr("code")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="wh-form-name">{t("org.warehouse.form.name")}</label>
          <Input id="wh-form-name" maxLength={200} autoComplete="off" value={form.name} onChange={setF("name")} {...inv("name")} />
          {fieldErr("name")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="wh-form-branch_id">{t("org.warehouse.form.branch")}</label>
          <Select id="wh-form-branch_id" value={form.branch_id} onChange={setF("branch_id")} {...inv("branch_id")}>
            <option value="">{t("org.warehouse.form.no_branch")}</option>
            {form.branch_id && !branches.some((b) => b.id === form.branch_id) && (
              <option value={form.branch_id}>{form.branch_id.slice(0, 8)}</option>
            )}
            {branches.map((b) => (
              <option key={b.id} value={b.id}>
                {b.code} — {b.name}
              </option>
            ))}
          </Select>
          {fieldErr("branch_id")}
        </div>
        {formError ? (
          <p role="alert" className="text-danger">
            {formError}
          </p>
        ) : null}
        {saved ? (
          <p role="status" className="text-success">
            {t("org.warehouse.form.saved")}
          </p>
        ) : null}
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>
            {t("common.save")}
          </Button>
          {editing ? (
            <Button type="button" variant="secondary" onClick={reset}>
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
          if (!deleting || !companyId) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = items?.find((x) => x.id === deleting.id) ?? deleting;
          await api.remove(companyId, row);
          if (editing?.id === deleting.id) reset();
          await load(1);
        }}
      />
    </div>
  );
}
