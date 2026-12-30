import { Button } from "@erp/ui";
import { useCallback, useMemo, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { createWarehouseApi } from "../org/api";
import type { Warehouse } from "../org/api";
import { createApiRecordSource } from "../records/api";
import { useApiLookupSource, useRefLabels } from "../records/ApiLookup";
import { BulkDelete } from "../records/BulkDelete";
import { ListView } from "../records/ListView";
import { rowTitle } from "../records/meta";
import type { Row } from "../records/meta";
import { DeleteDialog } from "../org/DeleteDialog";
import { OrgListPage } from "../org/OrgListPage";
import { OrgRecordForm, withFields } from "../org/OrgRecordForm";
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
const FORM_FIELDS = {
  code: { labelKey: "org.warehouse.form.code" },
  name: { labelKey: "org.warehouse.form.name" },
  branch_id: { labelKey: "org.warehouse.form.branch" },
};
const FORM_TEXT = {
  create: "org.warehouse.form.title", edit: "org.warehouse.form.edit_title", saved: "org.warehouse.form.saved", forbidden: "org.warehouse.forbidden_write",
};

function WarehousePageView({ meta, companyId }: OrgListContext) {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createWarehouseApi(client), [client]);
  const [gone, setGone] = useState<string[]>([]);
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
  const source = useMemo(() => createApiRecordSource({ client, meta, companyId }), [client, meta, companyId]);
  const formModel = useMemo(() => withFields(model, FORM_FIELDS), [model]);

  const canEdit = meta.actions?.edit === true;
  const canDelete = meta.actions?.delete === true;

  const rowActions = (row: Row) => {
    const item = row as unknown as Warehouse;
    return (
      <>
        {canEdit && (
          <Button variant="secondary" aria-label={`${t("org.edit")} ${item.code}`} onClick={() => setEditing(item.id)}>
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
          selectable={canDelete}
          gone={gone}
          bulkActions={(selected, select) => (
            <BulkDelete rows={selected} titleOf={(row) => rowTitle(model, row)} remove={(row) => api.remove(companyId, row as unknown as Warehouse)}
              onDone={(deleted, rest) => {
                select(rest);
                if (deleted.some((row) => row.id === editing)) setEditing(null);
                reload();
              }} />
          )}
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

      <OrgRecordForm model={formModel} source={source} companyId={companyId} text={FORM_TEXT} editing={editing} onClose={() => setEditing(null)} onChanged={reload} />
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={reload}
        onConfirm={async () => {
          if (!deleting) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = (rows.find((x) => x.id === deleting.id) as unknown as Warehouse | undefined) ?? deleting;
          await api.remove(companyId, row);
          if (editing === deleting.id) setEditing(null);
          setGone((ids) => [...ids, deleting.id]);
          reload();
        }}
      />
    </div>
  );
}
