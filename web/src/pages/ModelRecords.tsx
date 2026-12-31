import { ApiError } from "@erp/api-client";
import { Button } from "@erp/ui";
import { Suspense, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { DeleteDialog } from "../org/DeleteDialog";
import { allowAll } from "../org/useOrgList";
import { createApiListDataSource, createApiRecordSource } from "../records/api";
import { ApprovalPanel } from "../records/ApprovalPanel";
import { FormView } from "../records/FormView";
import { BulkDelete } from "../records/BulkDelete";
import { ListView } from "../records/ListView";
import { rowTitle } from "../records/meta";
import type { ModelMeta, Row } from "../records/meta";
import { ModelGate } from "../records/ModelGate";
import { PAGE_INTROS } from "../records/pageIntro";
import { useRouter } from "../router";

const NEW = "new";

/**
 * Halaman daftar + form generik satu model (ADR 0021 §6). Tidak ada kode web per modul: kolom, isian,
 * dan tombol datang dari metadata server, yang tetap otoritatif atas izin.
 */
export default function ModelRecords({ modelKey, titleKey }: { modelKey: string; titleKey: string }) {
  const { t } = useI18n();
  const { companyId = "", status } = useCompany();
  const loading = !companyId && (status === "loading" || status === "idle");
  return (
    <div>
      <h1 className="text-xl font-semibold">{t(titleKey)}</h1>
      {loading ? (
        <p role="status" className="text-muted">{t("page.loading")}</p>
      ) : (
        <ModelGate modelKey={modelKey} companyId={companyId} messages={{ error: t("errors.generic"), forbidden: t("records.forbidden") }}>
          {(meta) =>
            companyId || !meta.fields.some((f) => f.key === "company_id") ? (
              <Records meta={meta} companyId={companyId} />
            ) : (
              <p role="status" className="text-muted">{t("org.no_company")}</p>
            )
          }
        </ModelGate>
      )}
    </div>
  );
}

/** Record terbuka lewat `?id=` (`new` = tambah) agar bisa ditautkan; daftar tetap terpasang di belakangnya. */
function Records({ meta, companyId }: { meta: ModelMeta; companyId: string }) {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const { path, search, navigate } = useRouter();
  const name = t(meta.labelKey);
  const opened = new URLSearchParams(search).get("id");
  const [saved, setSaved] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = () => setReloadKey((n) => n + 1);
  const [gone, setGone] = useState<string[]>([]);
  const [deleting, setDeleting] = useState<Row | null>(null);
  const rows = useRef<Row[]>([]);
  const onRows = useCallback((next: Row[]) => {
    rows.current = next;
  }, []);

  // Company aktif sudah jelas dari bilah atas: tidak diulang sebagai kolom atau isian.
  const model = useMemo<ModelMeta>(() => ({ ...meta, fields: meta.fields.filter((f) => f.key !== "company_id") }), [meta]);
  const dataSource = useMemo(() => createApiListDataSource({ client, meta: model, companyId }), [client, model, companyId]);
  const source = useMemo(() => {
    const api = createApiRecordSource({ client, meta, companyId });
    return {
      ...api,
      async get(id: string) {
        try {
          return await api.get(id);
        } catch (e) {
          // Server hanya membuka record company aktif: tautan bisa menunjuk company lain, bukan data terhapus.
          if (companyId && e instanceof ApiError && e.code === "record.not_found") throw new ApiError({ status: 404, code: "record.not_in_company" });
          throw e;
        }
      },
    };
  }, [client, meta, companyId]);

  const titleOf = (row: Row) => rowTitle(meta, row);
  const open = (id: string) => {
    setSaved(false);
    navigate(`${path}?id=${encodeURIComponent(id)}`);
  };
  const close = () => navigate(path);
  const canDelete = meta.actions?.delete === true;
  const Intro = PAGE_INTROS[meta.key];

  return (
    <>
      <div hidden={opened !== null} className="my-3">
        {saved && <p role="status" className="mb-3 text-success">{t("records.page.saved", { name })}</p>}
        {Intro && (
          <Suspense fallback={null}>
            <Intro key={companyId} companyId={companyId} canCreate={meta.actions?.create === true} reloadKey={reloadKey} onChanged={reload} />
          </Suspense>
        )}
        <ListView
          model={model}
          dataSource={dataSource}
          can={allowAll}
          selectable={canDelete}
          gone={gone}
          bulkActions={(selected, select) => (
            <BulkDelete rows={selected} titleOf={titleOf} remove={(row) => source.remove(String(row[meta.idKey ?? "id"]), row.version)}
              onDone={(_, rest) => {
                select(rest);
                setSaved(false);
                reload();
              }} />
          )}
          onOpen={(row) => open(String(row[meta.idKey ?? "id"]))}
          onCreate={meta.actions?.create === true ? () => open(NEW) : undefined}
          rowActions={
            canDelete
              ? (row) => (
                  <Button variant="ghost" aria-label={`${t("org.delete")} ${titleOf(row)}`} onClick={() => setDeleting(row)}>
                    {t("org.delete")}
                  </Button>
                )
              : undefined
          }
          reloadKey={reloadKey}
          onRows={onRows}
          companyId={companyId}
          messages={{ search: t("records.page.search", { name }), empty: t("records.page.empty", { name }) }}
        />
      </div>
      {opened !== null && (
        <OpenRecord
          key={opened}
          id={opened === NEW ? undefined : opened}
          model={model}
          name={name}
          companyId={companyId}
          source={source}
          onClose={close}
          onStale={reload}
          onSaved={() => {
            reload();
            setSaved(true);
            close();
          }}
        />
      )}
      <DeleteDialog
        label={deleting ? titleOf(deleting) : null}
        onClose={() => setDeleting(null)}
        onStale={reload}
        onConfirm={async () => {
          if (!deleting) return;
          const id = String(deleting[meta.idKey ?? "id"]);
          // Versi terbaru dari daftar: dimuat ulang setelah konflik, jadi percobaan kedua tidak 409 lagi.
          const row = rows.current.find((r) => String(r[meta.idKey ?? "id"]) === id) ?? deleting;
          await source.remove(id, row.version);
          setSaved(false);
          setGone((ids) => [...ids, id]);
          reload();
        }}
      />
    </>
  );
}

interface OpenProps {
  id?: string;
  model: ModelMeta;
  name: string;
  companyId: string;
  source: ReturnType<typeof createApiRecordSource>;
  onClose: () => void;
  onStale: () => void;
  onSaved: () => void;
}

function OpenRecord({ id, model, name, companyId, source, onClose, onStale, onSaved }: OpenProps) {
  const { t } = useI18n();
  const titleId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  const writable = model.actions?.[id ? "edit" : "create"] === true;
  const title = !id ? "records.page.create" : writable ? "records.page.edit" : "records.page.view";
  return (
    <section aria-labelledby={titleId} className={`mt-3 flex flex-col gap-3 ${id && model.panels?.some((p) => p !== "approval") ? "max-w-5xl" : "max-w-3xl"}`}>
      <div>
        <Button variant="ghost" onClick={onClose}>
          <span aria-hidden="true">← </span>
          {t("records.page.back")}
        </Button>
      </div>
      <h2 id={titleId} ref={heading} tabIndex={-1} className="text-lg font-semibold">{t(title, { name })}</h2>
      {id || writable ? (
        <FormView model={model} can={allowAll} record={{ source, companyId, id }} forbiddenMessage={t("records.page.forbidden_write")} onSaved={onSaved} onConflict={onStale}
          extra={model.workflow && ((ctx) => <ApprovalPanel {...ctx} model={model} companyId={companyId} act={source.act} onChanged={onStale} />)} />
      ) : (
        <p role="alert" className="text-danger">{t("records.page.forbidden_write")}</p>
      )}
    </section>
  );
}
