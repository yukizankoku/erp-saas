import { Button, Input, Select } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { createBranchApi, createWarehouseApi, listAllBranches } from "../org/api";
import type { Branch, Warehouse } from "../org/api";
import { fieldErrorMap } from "../org/fieldErrors";
import { ListView } from "../records/ListView";
import type { Row } from "../records/meta";
import { DeleteDialog } from "../org/DeleteDialog";
import { OrgListPage } from "../org/OrgListPage";
import type { OrgListContext } from "../org/OrgListPage";
import { allowAll, useOrgList } from "../org/useOrgList";

type FieldKey = "code" | "name" | "branch_id";
const FIELDS = ["code", "name", "branch_id"] as const;
const BLANK = { code: "", name: "", branch_id: "" };

/** Gudang (CORE-ORG-03): daftar generik + buat/ubah untuk company aktif. Backend otoritatif atas izin. */
export default function Warehouses() {
  return (
    <OrgListPage modelKey="org.warehouse" i18n="org.warehouse">
      {(ctx) => <WarehousePageView {...ctx} />}
    </OrgListPage>
  );
}

const COLUMNS = ["code", "name", "branch_id"];

function WarehousePageView({ meta, companyId }: OrgListContext) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createWarehouseApi(client), [client]);
  const [deleting, setDeleting] = useState<Warehouse | null>(null);
  const branchApi = useMemo(() => createBranchApi(client), [client]);
  const [branches, setBranches] = useState<Branch[]>([]);
  const { model, dataSource } = useOrgList(client, meta, companyId, COLUMNS);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = () => setReloadKey((n) => n + 1);
  const rows = useRef<Row[]>([]);
  const onRows = useCallback((next: Row[]) => {
    rows.current = next;
  }, []);

  useEffect(() => {
    let alive = true;
    // Tanpa izin lihat cabang (403) dropdown kosong; gudang tetap bisa dikelola tanpa cabang.
    listAllBranches(branchApi, companyId).then(
      (b) => alive && setBranches(b),
      () => alive && setBranches([]),
    );
    return () => {
      alive = false;
    };
  }, [branchApi, companyId]);

  const fieldOptions = useMemo(
    () => ({
      branch_id: {
        options: branches.map((b) => ({ value: b.id, label: `${b.code} — ${b.name}` })),
        filterLabel: t("org.warehouse.filter.branch"),
        allLabel: t("org.warehouse.filter.all_branches"),
      },
    }),
    [branches, t],
  );

  const [form, setForm] = useState(BLANK);
  const [editing, setEditing] = useState<Warehouse | null>(null);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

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

  const canCreate = meta.actions?.create === true;
  const canEdit = meta.actions?.edit === true;
  const canDelete = meta.actions?.delete === true;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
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
      reload();
    } catch (err) {
      const byField = fieldErrorMap(err, FIELDS, t("org.warehouse.err.invalid_field"));
      setErrors(byField);
      if (isForbidden(err)) setFormError(t("org.warehouse.forbidden_write"));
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

  const rowActions = (row: Row) => {
    const item = row as unknown as Warehouse;
    return (
      <>
        {canEdit && (
          <Button variant="secondary" aria-label={`${t("org.edit")} ${item.code}`} onClick={() => edit(item)}>
            {t("org.edit")}
          </Button>
        )}
        {canDelete && (
          <Button variant="ghost" className="ml-2" aria-label={`${t("org.delete")} ${item.code}`} onClick={() => setDeleting(item)}>
            {t("org.delete")}
          </Button>
        )}
      </>
    );
  };

  return (
    <div>
      <p className="text-muted">{t("org.warehouse.intro")}</p>

      <div className="my-3">
        <ListView
          model={model}
          dataSource={dataSource}
          can={allowAll}
          selectable={false}
          rowActions={canEdit || canDelete ? rowActions : undefined}
          reloadKey={reloadKey}
          onRows={onRows}
        fieldOptions={fieldOptions}
          messages={{
            search: t("org.warehouse.search"),
            empty: t("org.warehouse.empty"),
            emptyFiltered: t("org.warehouse.empty_filtered"),
            error: t("org.warehouse.error"),
            forbidden: t("org.warehouse.forbidden"),
          }}
        />
      </div>

      {(editing ? canEdit : canCreate) && (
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
      )}
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={reload}
        onConfirm={async () => {
          if (!deleting) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = (rows.current.find((x) => x.id === deleting.id) as unknown as Warehouse | undefined) ?? deleting;
          await api.remove(companyId, row);
          if (editing?.id === deleting.id) reset();
          reload();
        }}
      />
    </div>
  );
}
