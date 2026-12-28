import { ApiError } from "@erp/api-client";
import { Badge, Button, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { createIamApi } from "../iam/api";
import type { PermissionMenu, Role } from "../iam/api";
import { DeleteRoleDialog } from "../iam/DeleteRoleDialog";
import { RoleForm, changedValues } from "../iam/RoleForm";
import type { RoleValues } from "../iam/RoleForm";
import { RolePermissions } from "../iam/RolePermissions";
import { useI18n } from "../i18n-context";
import { useRouter } from "../router";

const PAGE_SIZE = 50;

function LoadFailure({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  return (
    <div role="alert" className="my-2 flex flex-wrap items-center gap-2 text-danger">
      {errorMessage(error)}
      {isForbidden(error) ? null : <Button onClick={onRetry}>{t("org.retry")}</Button>}
    </div>
  );
}

/** Role & permission tenant (CORE-IAM-03). Backend otoritatif atas izin dan anti-eskalasi. */
export default function IamRoles() {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createIamApi(client), [client]);
  const { search, navigate } = useRouter();
  const selectedId = new URLSearchParams(search).get("id");

  const [items, setItems] = useState<Role[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [listError, setListError] = useState<unknown>(null);
  const [menus, setMenus] = useState<PermissionMenu[] | null>(null);
  const [menusError, setMenusError] = useState<unknown>(null);
  const [detail, setDetail] = useState<Role | null>(null);
  const [detailError, setDetailError] = useState<unknown>(null);
  const [can, setCan] = useState<{ create: boolean; edit: boolean; remove: boolean } | "error" | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const listSeq = useRef(0);
  const detailSeq = useRef(0);

  const loadList = useCallback(
    async (nextPage: number) => {
      const mine = ++listSeq.current;
      try {
        const res = await api.list(nextPage, PAGE_SIZE);
        if (mine !== listSeq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setListError(null);
      } catch (e) {
        if (mine !== listSeq.current) return;
        setListError(e);
        setItems((prev) => prev ?? []);
      }
    },
    [api],
  );
  const loadDetail = useCallback(
    async (id: string) => {
      const mine = ++detailSeq.current;
      setDetailError(null);
      try {
        const role = await api.get(id);
        if (mine === detailSeq.current) setDetail(role);
      } catch (e) {
        if (mine !== detailSeq.current) return;
        setDetail(null);
        setDetailError(e);
      }
    },
    [api],
  );
  const loadMenus = useCallback(async () => {
    try {
      setMenus(await api.permissions());
      setMenusError(null);
    } catch (e) {
      setMenusError(e);
    }
  }, [api]);
  const probe = useCallback(async () => {
    try {
      const [create, edit, remove] = await Promise.all([api.canCreate(), api.canEdit(), api.canDelete()]);
      setCan({ create, edit, remove });
    } catch {
      setCan("error");
    }
  }, [api]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadList(1);
    void loadMenus();
    void probe();
  }, [loadList, loadMenus, probe]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (selectedId) void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  const open = (id: string) => {
    setEditing(null);
    setNotice(null);
    setConflict(false);
    setDeleting(false);
    navigate(`/iam/roles?id=${id}`);
  };

  const create = async (values: RoleValues) => {
    setNotice(null);
    setConflict(false);
    const role = await api.create(values);
    open(role.id);
    setNotice(t("iam.roles.done.create"));
    await loadList(1);
  };

  const save = async (role: Role, values: RoleValues) => {
    setNotice(null);
    setConflict(false);
    const body = changedValues(role, values);
    if (Object.keys(body).length === 0) {
      setEditing(null);
      return;
    }
    try {
      const updated = await api.update(role, body);
      setDetail(updated);
      setItems((prev) => prev?.map((x) => (x.id === updated.id ? updated : x)) ?? prev);
      setEditing(null);
      setNotice(t("iam.roles.done.update"));
    } catch (e) {
      if (!(e instanceof ApiError && e.code === "record.version_conflict")) throw e;
      setEditing(null);
      setConflict(true);
      await Promise.all([loadDetail(role.id), loadList(1)]);
    }
  };

  const remove = async (role: Role) => {
    await api.remove(role);
    setDeleting(false);
    setDetail(null);
    navigate("/iam/roles");
    setNotice(t("iam.roles.done.delete", { name: role.name }));
    await loadList(1);
  };

  const count = (r: Role) => (r.grants_all ? t("iam.roles.all_permissions") : String(r.permissions.length));
  const builtIn = (r: Role) => (r.template_key ? <Badge tone="info">{t("iam.roles.built_in")}</Badge> : null);
  const current = detail && detail.id === selectedId ? detail : null;
  const writable = can !== null && can !== "error" ? can : { create: false, edit: false, remove: false };
  return (
    <div>
      <h1 className="text-xl font-semibold">{t("iam.roles.title")}</h1>
      <p className="text-muted">{t("iam.roles.intro")}</p>
      {notice ? (
        <p role="status" className="my-2 text-success">
          {notice}
        </p>
      ) : null}
      {conflict ? (
        <p role="alert" className="my-2 text-danger">
          {t("iam.roles.conflict")}
        </p>
      ) : null}
      {listError ? <LoadFailure error={listError} onRetry={() => void loadList(1)} /> : null}
      {isForbidden(listError) ? null : (
        <>
          {items === null ? (
            <p role="status" className="text-muted">
              {t("page.loading")}
            </p>
          ) : items.length === 0 ? (
            listError ? null : (
              <p role="status" className="text-muted">
                {t("iam.roles.empty")}
              </p>
            )
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>{t("iam.roles.field.name")}</Th>
                  <Th>{t("iam.roles.col.permissions")}</Th>
                  <Th>{t("iam.roles.col.type")}</Th>
                  <Th>{t("org.col.actions")}</Th>
                </tr>
              </thead>
              <tbody>
                {items.map((r) => (
                  <tr key={r.id}>
                    <Td>{r.name}</Td>
                    <Td>{count(r)}</Td>
                    <Td>{builtIn(r)}</Td>
                    <Td>
                      <Button aria-label={t("iam.roles.open_for", { name: r.name })} onClick={() => open(r.id)}>
                        {t("iam.roles.open")}
                      </Button>
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
          {hasMore ? (
            <Button className="mt-3" onClick={() => void loadList(page + 1)}>
              {t("org.load_more")}
            </Button>
          ) : null}
          {menusError ? <LoadFailure error={menusError} onRetry={() => void loadMenus()} /> : null}
          {can === "error" ? (
            <div role="alert" className="my-2 flex flex-wrap items-center gap-2 text-danger">
              {t("iam.roles.probe_error")}
              <Button onClick={() => void probe()}>{t("org.retry")}</Button>
            </div>
          ) : null}

          {selectedId ? (
            <section className="mt-8" aria-labelledby="role-detail-title">
              <h2 id="role-detail-title" className="text-lg font-semibold">
                {t("iam.roles.detail.title")}
              </h2>
              {detailError ? (
                <LoadFailure error={detailError} onRetry={() => void loadDetail(selectedId)} />
              ) : !current || !menus ? (
                menusError ? null : (
                  <p role="status" className="text-muted">
                    {t("page.loading")}
                  </p>
                )
              ) : editing === current.id && writable.edit ? (
                <RoleForm key={`${current.id}:${current.version}`} role={current} menus={menus} onSubmit={(v) => save(current, v)} onCancel={() => setEditing(null)} />
              ) : (
                <div className="flex flex-col gap-3">
                  <p className="flex flex-wrap items-center gap-2">
                    <strong>{current.name}</strong>
                    {builtIn(current)}
                  </p>
                  {current.description ? <p className="text-muted">{current.description}</p> : null}
                  <RolePermissions role={current} />
                  <div className="flex flex-wrap gap-2">
                    {writable.edit ? (
                      <Button
                        onClick={() => {
                          setNotice(null);
                          setConflict(false);
                          setEditing(current.id);
                        }}
                      >
                        {t("iam.roles.edit")}
                      </Button>
                    ) : null}
                    {writable.remove && !current.grants_all ? (
                      <Button
                        variant="danger"
                        onClick={() => {
                          setNotice(null);
                          setConflict(false);
                          setDeleting(true);
                        }}
                      >
                        {t("iam.roles.delete")}
                      </Button>
                    ) : null}
                  </div>
                  {deleting ? (
                    <DeleteRoleDialog
                      name={current.name}
                      onConfirm={() => remove(current)}
                      onStale={() => void Promise.all([loadDetail(current.id), loadList(1)])}
                      onClose={() => setDeleting(false)}
                    />
                  ) : null}
                </div>
              )}
            </section>
          ) : null}

          {writable.create && menus ? (
            <section className="mt-8">
              <RoleForm menus={menus} onSubmit={create} />
            </section>
          ) : null}
        </>
      )}
    </div>
  );
}
