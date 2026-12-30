import { Button } from "@erp/ui";
import { useCallback, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { createBranchApi } from "../org/api";
import type { Branch } from "../org/api";
import { createApiRecordSource } from "../records/api";
import { BulkDelete } from "../records/BulkDelete";
import { ListView } from "../records/ListView";
import { rowTitle } from "../records/meta";
import type { Row } from "../records/meta";
import { DeleteDialog } from "../org/DeleteDialog";
import { OrgListPage } from "../org/OrgListPage";
import { OrgRecordForm, timeZones, withFields } from "../org/OrgRecordForm";
import type { OrgListContext } from "../org/OrgListPage";
import { allowAll, useOrgList } from "../org/useOrgList";

/** Cabang (CORE-ORG-02): daftar generik + buat/ubah untuk company aktif. Backend otoritatif atas izin. */
export default function Branches() {
  return (
    <OrgListPage modelKey="org.branch" i18n="org.branch">
      {(ctx) => <BranchPageView {...ctx} />}
    </OrgListPage>
  );
}

const COLUMNS = ["code", "name", "address", "timezone"];
const FORM_TEXT = { create: "org.branch.form.title", edit: "org.branch.form.edit_title", saved: "org.branch.form.saved", forbidden: "org.branch.forbidden_write" };
const formFields = () => ({
  code: { labelKey: "org.branch.form.code" },
  name: { labelKey: "org.branch.form.name" },
  address: { labelKey: "org.branch.form.address" },
  timezone: { labelKey: "org.branch.form.timezone", hintKey: "org.branch.form.timezone_hint", suggestions: timeZones() },
});

function BranchPageView({ meta, companyId }: OrgListContext) {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createBranchApi(client), [client]);
  const [gone, setGone] = useState<string[]>([]);
  const [deleting, setDeleting] = useState<Branch | null>(null);
  const { model, dataSource } = useOrgList(client, meta, companyId, COLUMNS);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = () => setReloadKey((n) => n + 1);
  const rows = useRef<Row[]>([]);
  const onRows = useCallback((next: Row[]) => {
    rows.current = next;
  }, []);

  const [editing, setEditing] = useState<string | null>(null);
  const source = useMemo(() => createApiRecordSource({ client, meta, companyId }), [client, meta, companyId]);
  const formModel = useMemo(() => withFields(model, formFields()), [model]);

  const canEdit = meta.actions?.edit === true;
  const canDelete = meta.actions?.delete === true;

  const rowActions = (row: Row) => {
    const item = row as unknown as Branch;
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
      <p className="text-muted">{t("org.branch.intro")}</p>

      <div className="my-3">
        <ListView
          model={model}
          dataSource={dataSource}
          can={allowAll}
          selectable={canDelete}
          gone={gone}
          bulkActions={(selected, select) => (
            <BulkDelete rows={selected} titleOf={(row) => rowTitle(model, row)} remove={(row) => api.remove(companyId, row as unknown as Branch)}
              onDone={(deleted, rest) => {
                select(rest);
                if (deleted.some((row) => row.id === editing)) setEditing(null);
                reload();
              }} />
          )}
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

      <OrgRecordForm model={formModel} source={source} companyId={companyId} text={FORM_TEXT} editing={editing} onClose={() => setEditing(null)} onChanged={reload} />
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={reload}
        onConfirm={async () => {
          if (!deleting) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = (rows.current.find((x) => x.id === deleting.id) as unknown as Branch | undefined) ?? deleting;
          await api.remove(companyId, row);
          if (editing === deleting.id) setEditing(null);
          setGone((ids) => [...ids, deleting.id]);
          reload();
        }}
      />
    </div>
  );
}
