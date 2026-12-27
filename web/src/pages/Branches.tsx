import { ApiError } from "@erp/api-client";
import { Button, Input } from "@erp/ui";
import { useCallback, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { createBranchApi } from "../org/api";
import type { Branch } from "../org/api";
import { fieldErrorMap } from "../org/fieldErrors";
import { createApiRecordSource } from "../records/api";
import { ListView } from "../records/ListView";
import { rebase } from "../records/meta";
import type { Row } from "../records/meta";
import { DeleteDialog } from "../org/DeleteDialog";
import { OrgListPage } from "../org/OrgListPage";
import type { OrgListContext } from "../org/OrgListPage";
import { allowAll, useOrgList } from "../org/useOrgList";

type FieldKey = "code" | "name" | "address" | "timezone";
const FIELDS = ["code", "name", "address", "timezone"] as const;
const BLANK = { code: "", name: "", address: "", timezone: "" };

const toForm = (b: Branch) => ({ code: b.code, name: b.name, address: b.address, timezone: b.timezone ?? "" });

const zones = (): string[] => {
  try {
    return (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
  } catch {
    return [];
  }
};

/** Cabang (CORE-ORG-02): daftar generik + buat/ubah untuk company aktif. Backend otoritatif atas izin. */
export default function Branches() {
  return (
    <OrgListPage modelKey="org.branch" i18n="org.branch">
      {(ctx) => <BranchPageView {...ctx} />}
    </OrgListPage>
  );
}

const COLUMNS = ["code", "name", "address", "timezone"];

function BranchPageView({ meta, companyId }: OrgListContext) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createBranchApi(client), [client]);
  const [deleting, setDeleting] = useState<Branch | null>(null);
  const tzOptions = useMemo(() => zones(), []);
  const { model, dataSource } = useOrgList(client, meta, companyId, COLUMNS);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = () => setReloadKey((n) => n + 1);
  const rows = useRef<Row[]>([]);
  const onRows = useCallback((next: Row[]) => {
    rows.current = next;
  }, []);

  const [form, setForm] = useState(BLANK);
  const [editing, setEditing] = useState<Branch | null>(null);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  const setF = (k: FieldKey) => (e: { target: { value: string } }) => setForm((p) => ({ ...p, [k]: e.target.value }));
  // Baris yang sedang dibuka; respons untuk baris lain tak boleh menyentuh form.
  const editingId = useRef<string | null>(null);
  const edit = (b: Branch) => {
    editingId.current = b.id;
    setEditing(b);
    setForm(toForm(b));
    setErrors({});
    setFormError(null);
    setSaved(false);
  };
  const reset = () => {
    editingId.current = null;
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
    if (!form.code.trim()) next.code = t("org.branch.err.required");
    if (!form.name.trim()) next.name = t("org.branch.err.required");
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    const body = { code: form.code.trim(), name: form.name.trim(), address: form.address.trim(), timezone: form.timezone.trim() || null };
    const target = editing?.id ?? null;
    setBusy(true);
    try {
      if (editing) await api.update(companyId, editing, body);
      else await api.create(companyId, body);
      reload();
      if (editingId.current !== target) return;
      setSaved(true);
      reset();
    } catch (err) {
      if (editingId.current !== target) return;
      if (editing && err instanceof ApiError && err.code === "record.version_conflict") {
        await refresh(editing);
        return;
      }
      const byField = fieldErrorMap(err, FIELDS, t("org.branch.err.invalid_field"));
      setErrors(byField);
      if (isForbidden(err)) setFormError(t("org.branch.forbidden_write"));
      else if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  // Versi basi: ambil yang terbaru; isian yang sudah diubah dipertahankan, sisanya ikut server.
  const refresh = async (old: Branch) => {
    reload();
    try {
      const row = (await createApiRecordSource({ client, meta, companyId }).get(old.id)) as unknown as Branch;
      if (editingId.current !== row.id) return;
      setEditing(row);
      setForm((prev) => rebase(prev, toForm(old), toForm(row)));
      setFormError(t("records.form.conflict"));
    } catch (e) {
      if (editingId.current === old.id) setFormError(errorMessage(e));
    }
  };

  const fieldErr = (k: FieldKey) =>
    errors[k] ? (
      <span id={`branch-form-${k}-err`} className="text-danger">
        {errors[k]}
      </span>
    ) : null;
  const inv = (k: FieldKey) => ({ "aria-invalid": errors[k] ? true : undefined, "aria-describedby": errors[k] ? `branch-form-${k}-err` : undefined });

  const rowActions = (row: Row) => {
    const item = row as unknown as Branch;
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
      <p className="text-muted">{t("org.branch.intro")}</p>

      <div className="my-3">
        <ListView
          model={model}
          dataSource={dataSource}
          can={allowAll}
          selectable={false}
          rowActions={canEdit || canDelete ? rowActions : undefined}
          reloadKey={reloadKey}
          onRows={onRows}
          companyId={companyId}
          messages={{
            search: t("org.branch.search"),
            empty: t("org.branch.empty"),
            emptyFiltered: t("org.branch.empty_filtered"),
            error: t("org.branch.error"),
            forbidden: t("org.branch.forbidden"),
          }}
        />
      </div>

      {(editing ? canEdit : canCreate) && (
      <form className="mt-6 flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="branch-form-title">
        <h2 id="branch-form-title" className="text-lg font-semibold">
          {editing ? t("org.branch.form.edit_title") : t("org.branch.form.title")}
        </h2>
        <div className="flex flex-col gap-1">
          <label htmlFor="branch-form-code">{t("org.branch.form.code")}</label>
          <Input id="branch-form-code" maxLength={32} autoComplete="off" value={form.code} onChange={setF("code")} {...inv("code")} />
          {fieldErr("code")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="branch-form-name">{t("org.branch.form.name")}</label>
          <Input id="branch-form-name" maxLength={200} autoComplete="off" value={form.name} onChange={setF("name")} {...inv("name")} />
          {fieldErr("name")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="branch-form-address">{t("org.branch.form.address")}</label>
          <Input id="branch-form-address" autoComplete="off" value={form.address} onChange={setF("address")} {...inv("address")} />
          {fieldErr("address")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="branch-form-timezone">{t("org.branch.form.timezone")}</label>
          <Input id="branch-form-timezone" list="branch-tz-list" placeholder="Asia/Jakarta" autoComplete="off" value={form.timezone} onChange={setF("timezone")} {...inv("timezone")} />
          <datalist id="branch-tz-list">
            {tzOptions.map((z) => (
              <option key={z} value={z} />
            ))}
          </datalist>
          <span className="text-muted">{t("org.branch.form.timezone_hint")}</span>
          {fieldErr("timezone")}
        </div>
        {formError ? (
          <p role="alert" className="text-danger">
            {formError}
          </p>
        ) : null}
        {saved ? (
          <p role="status" className="text-success">
            {t("org.branch.form.saved")}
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
          const row = (rows.current.find((x) => x.id === deleting.id) as unknown as Branch | undefined) ?? deleting;
          await api.remove(companyId, row);
          if (editing?.id === deleting.id) reset();
          reload();
        }}
      />
    </div>
  );
}
