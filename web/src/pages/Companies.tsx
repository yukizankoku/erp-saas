import { ApiError } from "@erp/api-client";
import { Button } from "@erp/ui";
import { useCallback, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { createOrgApi, maskNpwp } from "../org/api";
import { CompanyLogo } from "../org/CompanyLogo";
import type { CompanyRow } from "../org/api";
import { DeleteDialog } from "../org/DeleteDialog";
import { OrgRecordForm, timeZones, withFields } from "../org/OrgRecordForm";
import { useRouter } from "../router";
import { allowAll, useOrgList } from "../org/useOrgList";
import { createApiRecordSource } from "../records/api";
import { flattenCustom } from "../records/custom";
import { ListView } from "../records/ListView";
import type { ModelMeta, Row } from "../records/meta";
import { useModelMeta } from "../records/useModelMeta";

const COLUMNS = ["code", "legal_name", "npwp", "functional_currency", "timezone"];
const MONTHS = Array.from({ length: 12 }, (_, i) => ({ value: String(i + 1), labelKey: "", label: { id: String(i + 1), en: String(i + 1) } }));
const FORM_TEXT = { create: "companies.form.create", edit: "companies.form.edit", saved: "companies.form.saved", forbidden: "companies.forbidden_write" };
const formFields = (editing: boolean) => ({
  code: { labelKey: "companies.form.code" },
  legal_name: { labelKey: "companies.form.legal_name" },
  // Format bertanda baca (20 karakter) diterima server; `maxLength` kolom hanya menghitung digit.
  npwp: { labelKey: "companies.form.npwp", maxLength: 25, ...(editing && { hintKey: "companies.form.npwp_keep" }) },
  address: { labelKey: "companies.form.address" },
  functional_currency: { labelKey: "companies.form.functional_currency", required: true },
  timezone: { labelKey: "companies.form.timezone", required: true, suggestions: timeZones() },
  default_language: { labelKey: "companies.form.default_language", required: true },
  fiscal_year_start_month: { labelKey: "companies.form.fiscal_year_start_month", required: true, options: MONTHS },
});
// NPWP tidak diisi ulang saat ubah (disamarkan); kosong = tidak diubah.
const withoutNpwp = (row: Row): Row => ({ ...row, npwp: "" });

interface ListProps {
  meta: ModelMeta;
  companyId: string;
  reloadKey: number;
  onRows: (rows: Row[]) => void;
  rowActions?: (row: Row) => ReactNode;
  onImported: () => void;
}

/** Daftar generik dari metadata; NPWP disamarkan sebelum masuk ke list. */
function CompanyList({ meta, companyId, reloadKey, onRows, rowActions, onImported }: ListProps) {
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
      onImported={onImported}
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
  const { api: client } = useAuth();
  const { reload, companyId = "", companies, status } = useCompany();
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
  const canEdit = meta?.actions?.edit === true;
  const canDelete = meta?.actions?.delete === true;
  // Panduan perusahaan pertama (#26). Setelah dibuat, `main` di-mount ulang karena company aktif berubah;
  // pengguna diarahkan ke Beranda yang menandai langkah ini selesai dan menampilkan langkah berikutnya.
  const { navigate } = useRouter();
  const noCompany = status === "ready" && companies.length === 0;
  const guide = meta?.actions?.create === true && noCompany;

  const [editing, setEditing] = useState<string | null>(null);
  const formModel = useMemo(() => meta && withFields(meta, formFields(editing !== null)), [meta, editing]);
  const source = useMemo(() => {
    if (!meta) return null;
    const api = createApiRecordSource({ client, meta, companyId });
    return { ...api, get: async (id: string) => withoutNpwp(await api.get(id)) };
  }, [client, meta, companyId]);

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("companies.title")}</h1>
      <p className="text-muted">{t("companies.intro")}</p>
      {guide && (
        <section aria-labelledby="first-company" className="mt-3 max-w-2xl rounded-md border border-border bg-surface p-3">
          <h2 id="first-company" className="font-semibold">{t("companies.first.title")}</h2>
          <p className="mt-1 text-sm">{t("companies.first.body")}</p>
        </section>
      )}

      <div className="my-3">
        {meta ? (
          <CompanyList
            meta={meta}
            companyId={companyId}
            reloadKey={reloadKey}
            onImported={reload}
            onRows={onRows}
            rowActions={
              canEdit || canDelete
                ? (row) => {
                    const c = row as unknown as CompanyRow;
                    return (
                      <>
                        {canEdit && (
                          <Button variant="secondary" aria-label={t("companies.edit_row", { name: c.legal_name })} onClick={() => setEditing(c.id)}>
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

      {formModel && source && (
        <OrgRecordForm
          model={formModel}
          source={source}
          companyId={companyId}
          text={FORM_TEXT}
          editing={editing}
          onClose={() => setEditing(null)}
          onChanged={() => {
            reloadList();
            reload();
            if (guide && editing === null) navigate("/");
          }}
          extra={({ row, replace, refresh }) => (
            <CompanyLogo
              company={row as unknown as CompanyRow}
              api={api}
              onChanged={(next) => {
                replace(withoutNpwp(flattenCustom(next, formModel)));
                reloadList();
              }}
              onStale={refresh}
            />
          )}
        />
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
          if (editing === deleting.id) setEditing(null);
          reloadList();
          reload(); // pemilih company: company aktif yang dihapus diganti company pertama
        }}
      />
    </div>
  );
}
