import { Badge, Button, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { createFieldsApi } from "../customFields/api";
import type { Definition, FieldModelList } from "../customFields/api";
import { DeleteFieldDialog } from "../customFields/DeleteFieldDialog";
import { FieldForm } from "../customFields/FieldForm";
import { createIamApi } from "../iam/api";
import type { Role } from "../iam/api";
import { useI18n } from "../i18n-context";
import { clearMetaCache } from "../records/metaCache";

/** Pengaturan field kustom (CORE-DYN-01) untuk company aktif. Backend otoritatif atas izin dan scope. */
export default function CustomFields() {
  const { t } = useI18n();
  const { companyId, status } = useCompany();
  if (status === "idle" || status === "loading") {
    return (
      <div>
        <h1 className="text-xl font-semibold">{t("custom_fields.title")}</h1>
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      </div>
    );
  }
  // `key`: ganti company → daftar dan form mulai dari awal.
  return <Fields key={companyId ?? ""} />;
}

function Fields() {
  const { t, locale } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const { companyId, companies } = useCompany();
  const api = useMemo(() => createFieldsApi(client), [client]);
  const iam = useMemo(() => createIamApi(client), [client]);
  const [models, setModels] = useState<FieldModelList | null>(null);
  const [modelKey, setModelKey] = useState("");
  const [items, setItems] = useState<Definition[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [roles, setRoles] = useState<Role[] | null>(null);
  const [editing, setEditing] = useState<Definition | "new" | null>(null);
  const [deleting, setDeleting] = useState<Definition | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  const seq = useRef(0);
  const heading = useRef<HTMLHeadingElement>(null);

  const loadModels = useCallback(async () => {
    try {
      const found = await api.models();
      setModels(found);
      setModelKey((k) => (found.items.some((m) => m.key === k) ? k : (found.items[0]?.key ?? "")));
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [api]);
  const loadList = useCallback(
    async (key: string, nextPage: number) => {
      const mine = ++seq.current;
      try {
        const res = await api.list(key, nextPage);
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setError(null);
      } catch (e) {
        if (mine === seq.current) setError(e);
      }
    },
    [api],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadModels();
    // Tanpa izin lihat peran, batas peran tampil tetapi tidak bisa diubah.
    iam.allRoles().then(setRoles, () => setRoles(null));
  }, [loadModels, iam]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (modelKey) void loadList(modelKey, 1);
  }, [loadList, modelKey]);

  const placeName = (id: string | null) => {
    if (!id) return t("custom_fields.place.all");
    const c = companies.find((x) => x.id === id);
    return c ? `${c.code} — ${c.legal_name}` : id.slice(0, 8);
  };
  const nameOf = (d: Definition) => (locale === "en" && d.label.en) || d.label.id || d.field_key;
  const model = models?.items.find((m) => m.key === modelKey);
  const places = [
    ...(models?.can_create_shared ? [{ id: null, name: placeName(null) }] : []),
    ...(models?.can_create_company && model?.has_company && companyId ? [{ id: companyId, name: placeName(companyId) }] : []),
  ];
  /** Kembali ke daftar; metadata form dan daftar data memuat field yang baru. */
  const done = async (message: string) => {
    clearMetaCache();
    setEditing(null);
    setDeleting(null);
    setNotice(message);
    heading.current?.focus();
    await loadList(modelKey, 1);
  };
  /** Field yang dibatasi tetapi dipakai alur persetujuan: nilainya masih bisa ditebak dari jalur yang terpilih. */
  const warnFlows = async (row: Definition) => {
    if (!row.visible_role_ids) return;
    try {
      const { flows } = await api.usage(row.id);
      if (flows.length > 0) setWarning(t("custom_fields.flows.exposed", { name: nameOf(row), flows: flows.join(", ") }));
    } catch {
      setWarning(t("custom_fields.flows.unknown", { name: nameOf(row) }));
    }
  };
  const clearMessages = () => {
    setNotice(null);
    setWarning(null);
  };

  const title = (
    <h1 ref={heading} tabIndex={-1} className="text-xl font-semibold">
      {t("custom_fields.title")}
    </h1>
  );
  if (isForbidden(error)) {
    return (
      <div>
        {title}
        <p role="alert" className="text-danger">
          {t("custom_fields.forbidden")}
        </p>
      </div>
    );
  }
  if (editing !== null) {
    return (
      <div>
        {title}
        <FieldForm
          api={api}
          modelKey={modelKey}
          targets={models?.items.map((m) => m.key) ?? []}
          roles={roles}
          places={places}
          placeName={placeName}
          editing={editing === "new" ? null : editing}
          onCancel={() => setEditing(null)}
          onSaved={(row) => {
            void done(t(editing === "new" ? "custom_fields.done.create" : "custom_fields.done.update", { name: nameOf(row) }));
            void warnFlows(row);
          }}
        />
      </div>
    );
  }
  return (
    <div>
      {title}
      <p className="text-muted">{t("custom_fields.intro")}</p>
      {error ? (
        <div role="alert" className="my-2 flex flex-wrap items-center gap-2 text-danger">
          {errorMessage(error)}
          <Button variant="secondary" onClick={() => void (models ? loadList(modelKey, page) : loadModels())}>
            {t("org.retry")}
          </Button>
        </div>
      ) : null}
      {notice ? (
        <p role="status" className="my-2 text-success">
          {notice}
        </p>
      ) : null}
      {warning ? (
        <p role="alert" className="my-2 break-words text-warning">
          {warning}
        </p>
      ) : null}
      {models && models.items.length === 0 ? <p className="mt-3 text-muted">{t("custom_fields.no_models")}</p> : null}
      {models && models.items.length > 0 ? (
        <div className="my-3 flex flex-wrap items-end gap-3">
          <div className="flex w-full flex-col gap-1 sm:w-64">
            <label htmlFor="cf-model">{t("custom_fields.model")}</label>
            <Select
              id="cf-model"
              value={modelKey}
              onChange={(e) => {
                setItems(null);
                clearMessages();
                setModelKey(e.target.value);
              }}
            >
              {models.items.map((m) => (
                <option key={m.key} value={m.key}>
                  {t(`model.${m.key}`)}
                </option>
              ))}
            </Select>
          </div>
          {places.length > 0 ? (
            <Button
              variant="primary"
              onClick={() => {
                clearMessages();
                setEditing("new");
              }}
            >
              {t("custom_fields.add")}
            </Button>
          ) : null}
        </div>
      ) : null}
      {items === null ? (
        error || models?.items.length === 0 ? null : (
          <p role="status" className="text-muted">
            {t("page.loading")}
          </p>
        )
      ) : items.length === 0 ? (
        <p role="status" className="text-muted">
          {t("custom_fields.empty")}
        </p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("custom_fields.col.label")}</Th>
              <Th>{t("custom_fields.col.type")}</Th>
              <Th>{t("custom_fields.col.place")}</Th>
              <Th>{t("custom_fields.col.rules")}</Th>
              <Th>{t("custom_fields.col.status")}</Th>
              <Th>{t("org.col.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((d) => (
              <tr key={d.id}>
                <Td className="min-w-40 break-words">
                  {nameOf(d)}
                  <code className="block break-all text-muted">{d.field_key}</code>
                </Td>
                <Td>{t(`custom_fields.type.${d.field_type}`)}</Td>
                <Td>{placeName(d.company_id)}</Td>
                <Td>
                  <div className="flex flex-wrap gap-1">
                    {d.required ? <Badge tone="info">{t("custom_fields.rule.required")}</Badge> : null}
                    {d.filterable ? <Badge>{t("custom_fields.rule.filterable")}</Badge> : null}
                    {d.personal ? <Badge tone="warning">{t("custom_fields.rule.personal")}</Badge> : null}
                    {d.visible_role_ids || d.editable_role_ids ? <Badge tone="warning">{t("custom_fields.rule.limited")}</Badge> : null}
                  </div>
                </Td>
                <Td>
                  <Badge tone={d.active ? "success" : "neutral"}>{t(d.active ? "custom_fields.status.active" : "custom_fields.status.inactive")}</Badge>
                </Td>
                <Td>
                  {d.can_manage ? (
                    <div className="flex flex-wrap gap-2">
                      <Button
                        variant="secondary"
                        aria-label={`${t("org.edit")} ${nameOf(d)}, ${placeName(d.company_id)}`}
                        onClick={() => {
                          clearMessages();
                          setEditing(d);
                        }}
                      >
                        {t("org.edit")}
                      </Button>
                      <Button variant="ghost" aria-label={`${t("org.delete")} ${nameOf(d)}, ${placeName(d.company_id)}`} onClick={() => setDeleting(d)}>
                        {t("org.delete")}
                      </Button>
                    </div>
                  ) : (
                    <span className="text-muted">{t("custom_fields.view_only")}</span>
                  )}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {hasMore ? (
        <Button className="mt-3" variant="secondary" onClick={() => void loadList(modelKey, page + 1)}>
          {t("org.load_more")}
        </Button>
      ) : null}
      {deleting ? (
        <DeleteFieldDialog
          key={deleting.id}
          name={nameOf(deleting)}
          usage={() => api.usage(deleting.id)}
          onClose={() => setDeleting(null)}
          onStale={() => void loadList(modelKey, 1)}
          onConfirm={async () => {
            await api.remove(deleting);
            await done(t("custom_fields.done.delete", { name: nameOf(deleting) }));
          }}
        />
      ) : null}
    </div>
  );
}
