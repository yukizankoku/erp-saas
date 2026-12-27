import { Button } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { createWarehouseApi } from "../org/api";
import type { Warehouse } from "../org/api";
import { createApiRecordSource } from "../records/api";
import { useApiLookupSource, useRefLabels } from "../records/ApiLookup";
import { FormView } from "../records/FormView";
import { ListView } from "../records/ListView";
import type { Row } from "../records/meta";
import { DeleteDialog } from "../org/DeleteDialog";
import { OrgListPage } from "../org/OrgListPage";
import type { OrgListContext } from "../org/OrgListPage";
import { allowAll, useOrgList } from "../org/useOrgList";

/** Gudang (CORE-ORG-03): daftar generik + buat/ubah untuk company aktif. Backend otoritatif atas izin. */
export default function Warehouses() {
  return (
    <OrgListPage modelKey="org.warehouse" i18n="org.warehouse">
      {(ctx) => <WarehousePageView {...ctx} />}
    </OrgListPage>
  );
}

const COLUMNS = ["code", "name", "branch_id"];
const FORM_LABELS: Record<string, string> = {
  code: "org.warehouse.form.code",
  name: "org.warehouse.form.name",
  branch_id: "org.warehouse.form.branch",
};

function WarehousePageView({ meta, companyId }: OrgListContext) {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createWarehouseApi(client), [client]);
  const [deleting, setDeleting] = useState<Warehouse | null>(null);
  const { model, dataSource } = useOrgList(client, meta, companyId, COLUMNS);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = () => setReloadKey((n) => n + 1);
  const [rows, setRows] = useState<Row[]>([]);
  const onRows = useCallback((next: Row[]) => setRows(next), []);

  // Label cabang hanya untuk baris yang dimuat; filter & form mencari ke server.
  const branches = useApiLookupSource("org.branch", companyId);
  const branchLabels = useRefLabels(branches, rows.flatMap((r) => (r.branch_id && !r.branch_id_label ? [String(r.branch_id)] : [])));
  const fieldOptions = useMemo(
    () => ({
      branch_id: {
        options: branchLabels,
        lookup: branches ?? undefined,
        filterLabel: t("org.warehouse.filter.branch"),
      },
    }),
    [branchLabels, branches, t],
  );

  const [editing, setEditing] = useState<string | null>(null);
  const [formNo, setFormNo] = useState(0);
  const [saved, setSaved] = useState(false);
  const source = useMemo(() => createApiRecordSource({ client, meta, companyId }), [client, meta, companyId]);
  const formModel = useMemo(
    () => ({ ...model, fields: model.fields.map((f) => ({ ...f, labelKey: FORM_LABELS[f.key] ?? f.labelKey })) }),
    [model],
  );
  // Simpan yang selesai setelah pengguna pindah baris tak boleh menutup form baris lain.
  const formKey = editing ?? `new-${formNo}`;
  const openForm = useRef(formKey);
  useEffect(() => {
    openForm.current = formKey;
  }, [formKey]);
  const reset = () => {
    setEditing(null);
    setFormNo((n) => n + 1);
  };
  const edit = (w: Warehouse) => {
    setEditing(w.id);
    setSaved(false);
  };

  const canCreate = meta.actions?.create === true;
  const canEdit = meta.actions?.edit === true;
  const canDelete = meta.actions?.delete === true;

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
          companyId={companyId}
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
        <section className="mt-6 flex max-w-xl flex-col gap-3" aria-labelledby="wh-form-title">
          <h2 id="wh-form-title" className="text-lg font-semibold">
            {editing ? t("org.warehouse.form.edit_title") : t("org.warehouse.form.title")}
          </h2>
          <FormView
            key={formKey}
            model={formModel}
            can={allowAll}
            record={{ source, companyId, id: editing ?? undefined }}
            forbiddenMessage={t("org.warehouse.forbidden_write")}
            onSubmit={() => setSaved(false)}
            onSaved={() => {
              reload();
              if (openForm.current !== formKey) return;
              setSaved(true);
              reset();
            }}
            onConflict={reload}
            onCancel={editing ? reset : undefined}
          />
          {saved ? (
            <p role="status" className="text-success">
              {t("org.warehouse.form.saved")}
            </p>
          ) : null}
        </section>
      )}
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={reload}
        onConfirm={async () => {
          if (!deleting) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = (rows.find((x) => x.id === deleting.id) as unknown as Warehouse | undefined) ?? deleting;
          await api.remove(companyId, row);
          if (editing === deleting.id) reset();
          reload();
        }}
      />
    </div>
  );
}
