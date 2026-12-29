import { ApiError } from "@erp/api-client";
import { Badge, Button, Dialog, DialogContent, Input, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { UserPhoto } from "../account/UserPhoto";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { createIamApi } from "../iam/api";
import type { IamApi, Member, MemberAccess, MemberListItem, MemberStatus } from "../iam/api";
import { InvitationsPanel } from "../iam/InvitationsPanel";
import { MemberRolesForm } from "../iam/MemberRolesForm";
import { isWholeCompany, scopeKey, useCompanyUnits, useScopeLabel } from "../iam/memberScopes";
import { MemberScopesForm } from "../iam/MemberScopesForm";
import { RolePermissions } from "../iam/RolePermissions";
import { useSubmit } from "../iam/useSubmit";
import { useI18n } from "../i18n-context";
import { useDebouncedValue } from "../org/useDebouncedValue";
import { Link, useRouter } from "../router";

const PAGE_SIZE = 50;
const LIST = "/iam/members";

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

function StatusBadge({ status }: { status: string }) {
  const { t } = useI18n();
  return <Badge tone={status === "active" ? "success" : "neutral"}>{t(status === "active" ? "iam.members.status.active" : "iam.members.status.inactive")}</Badge>;
}

/** Owner (`grants_all`) selalu melihat semua data, walau tanpa `scope_all`. */
const seesAll = (m: { scope_all: boolean; roles: { grants_all: boolean }[] }): boolean => m.scope_all || m.roles.some((r) => r.grants_all);

interface Filter {
  q: string;
  status: MemberStatus | "";
}

function MemberList({ api, filter, onFilter }: { api: IamApi; filter: Filter; onFilter: (f: Filter) => void }) {
  const { t } = useI18n();
  const { q, status } = filter;
  const search = useDebouncedValue(q);
  const [items, setItems] = useState<MemberListItem[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const seq = useRef(0);

  const load = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      try {
        const res = await api.members(nextPage, PAGE_SIZE, { q: search, status });
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setError(null);
      } catch (e) {
        if (mine === seq.current) setError(e);
      }
    },
    [api, search, status],
  );
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(1);
  }, [load]);

  if (isForbidden(error)) return <LoadFailure error={error} onRetry={() => undefined} />;
  return (
    <>
      <div className="my-3 flex flex-wrap items-end gap-3">
        <div className="flex w-full flex-col gap-1 sm:w-64">
          <label htmlFor="member-q">{t("iam.members.search")}</label>
          <Input id="member-q" type="search" maxLength={100} value={q} onChange={(e) => onFilter({ ...filter, q: e.target.value })} />
        </div>
        <div className="flex w-full flex-col gap-1 sm:w-48">
          <label htmlFor="member-status">{t("iam.members.col.status")}</label>
          <Select id="member-status" value={status} onChange={(e) => onFilter({ ...filter, status: e.target.value as MemberStatus | "" })}>
            <option value="">{t("iam.members.status.any")}</option>
            <option value="active">{t("iam.members.status.active")}</option>
            <option value="inactive">{t("iam.members.status.inactive")}</option>
          </Select>
        </div>
      </div>
      {error ? <LoadFailure error={error} onRetry={() => void load(1)} /> : null}
      {items === null ? (
        error ? null : (
          <p role="status" className="text-muted">
            {t("page.loading")}
          </p>
        )
      ) : items.length === 0 ? (
        <p role="status" className="text-muted">
          {t("iam.members.empty")}
        </p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("iam.members.col.name")}</Th>
              <Th>{t("iam.members.col.roles")}</Th>
              <Th>{t("iam.members.col.access")}</Th>
              <Th>{t("iam.members.col.status")}</Th>
              <Th>{t("org.col.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((m) => (
              <tr key={m.id}>
                <Td>
                  <div>{m.full_name}</div>
                  <div className="text-muted">{m.email}</div>
                </Td>
                <Td>{m.roles.map((r) => r.name).join(", ") || t("iam.members.no_roles")}</Td>
                <Td>{t(seesAll(m) ? "iam.members.access.all" : "iam.members.access.limited")}</Td>
                <Td>
                  <StatusBadge status={m.status} />
                </Td>
                <Td>
                  <Link to={`${LIST}?id=${m.id}`} className="underline" aria-label={t("iam.members.open_for", { name: m.full_name })}>
                    {t("iam.members.open")}
                  </Link>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {hasMore ? (
        <Button className="mt-3" onClick={() => void load(page + 1)}>
          {t("org.load_more")}
        </Button>
      ) : null}
    </>
  );
}

function MemberDetail({ api, id }: { api: IamApi; id: string }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const [member, setMember] = useState<Member | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [access, setAccess] = useState<MemberAccess | null>(null);
  const [probeFailed, setProbeFailed] = useState(false);
  const [editing, setEditing] = useState<"roles" | "scopes" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [suspending, setSuspending] = useState(false);
  const [checking, setChecking] = useState(false);
  const status = useSubmit();
  const heading = useRef<HTMLHeadingElement>(null);
  const units = useCompanyUnits((member?.scopes ?? []).filter((s) => !isWholeCompany(s)).map((s) => s.company_id));
  const scopeLabel = useScopeLabel(units);

  const load = useCallback(async () => {
    setError(null);
    try {
      setMember(await api.member(id));
    } catch (e) {
      setMember(null);
      setError(e);
    }
  }, [api, id]);
  const probe = useCallback(async () => {
    try {
      setAccess(await api.memberAccess());
      setProbeFailed(false);
    } catch {
      setProbeFailed(true);
    }
  }, [api]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
    void probe();
  }, [load, probe]);
  // Isi halaman berganti dari daftar ke detail: pindahkan fokus agar pembaca layar ikut.
  useEffect(() => heading.current?.focus(), []);

  const reset = () => {
    setNotice(null);
    setConflict(false);
    status.clear();
  };
  const startEdit = (what: "roles" | "scopes") => {
    reset();
    setEditing(what);
  };
  const save = async (action: () => Promise<Member>, done: string) => {
    reset();
    try {
      setMember(await action());
      setNotice(t(done));
    } catch (e) {
      if (!(e instanceof ApiError && e.code === "record.version_conflict")) throw e;
      setConflict(true);
      await load();
    }
    setEditing(null);
  };
  const changeStatus = async (action: () => Promise<void>, done: string) => {
    await action();
    setSuspending(false);
    setEditing(null);
    await load(); // `version` ikut berubah
    setNotice(t(done));
  };
  const openSuspend = async () => {
    reset();
    setSuspending(true);
    // Paket bisa berakhir sejak halaman dibuka; konfirmasi harus menyebut akibatnya dengan benar.
    setChecking(true);
    await probe();
    setChecking(false);
  };

  const self = member !== null && member.user_id === user?.id;
  const canEdit = Boolean(access?.edit) && !self;
  const canWrite = canEdit && !access?.readOnly;
  return (
    <section aria-labelledby="member-title">
      <p>
        <Link to={LIST} className="underline">
          {t("iam.members.back")}
        </Link>
      </p>
      <h2 id="member-title" ref={heading} tabIndex={-1} className="mt-3 text-lg font-semibold">
        {member?.full_name ?? t("iam.members.detail.title")}
      </h2>
      {notice ? (
        <p role="status" className="my-2 text-success">
          {notice}
        </p>
      ) : null}
      {conflict ? (
        <p role="alert" className="my-2 text-danger">
          {t("iam.members.conflict")}
        </p>
      ) : null}
      {probeFailed ? (
        <div role="alert" className="my-2 flex flex-wrap items-center gap-2 text-danger">
          {t("iam.members.probe_error")}
          <Button onClick={() => void probe()}>{t("org.retry")}</Button>
        </div>
      ) : null}
      {error ? (
        <LoadFailure error={error} onRetry={() => void load()} />
      ) : !member ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : (
        <div className="flex flex-col gap-6">
          <div className="flex flex-col gap-2">
            <p className="flex flex-wrap items-center gap-2">
              <UserPhoto name={member.full_name} version={member.photo_updated_at} load={() => api.photo(member.id)} className="size-12 text-lg" />
              <span className="text-muted">{member.email}</span>
              <StatusBadge status={member.status} />
            </p>
            {self ? <p className="text-muted">{t("iam.members.self_note")}</p> : null}
            {canEdit && access?.readOnly ? <p className="text-warning">{t("iam.members.read_only_note")}</p> : null}
            {status.error && !suspending ? (
              <p role="alert" className="text-danger">
                {status.error}
              </p>
            ) : null}
            {canEdit && member.status === "active" ? (
              <div>
                <Button variant="danger" onClick={() => void openSuspend()}>
                  {t("iam.members.suspend")}
                </Button>
              </div>
            ) : null}
            {canWrite && member.status !== "active" ? (
              <div>
                <Button
                  disabled={status.busy}
                  onClick={() => {
                    reset();
                    void status.run(() => changeStatus(() => api.reactivate(member.id), "iam.members.done.reactivate"));
                  }}
                >
                  {t("iam.members.reactivate")}
                </Button>
              </div>
            ) : null}
          </div>

          <section aria-labelledby="member-roles" className="flex flex-col gap-3">
            <h3 id="member-roles" className="font-semibold">
              {t("iam.members.col.roles")}
            </h3>
            {editing === "roles" && canWrite ? (
              <MemberRolesForm
                key={member.version}
                api={api}
                member={member}
                onSubmit={(ids) => save(() => api.setMemberRoles(member, ids), "iam.members.done.roles")}
                onCancel={() => setEditing(null)}
              />
            ) : (
              <>
                {member.roles.length === 0 ? <p className="text-muted">{t("iam.members.no_roles")}</p> : null}
                {member.roles.map((r) => (
                  <details key={r.id} className="rounded-lg border border-border p-3">
                    <summary className="cursor-pointer">
                      {r.name} {r.template_key ? <Badge tone="info">{t("iam.roles.built_in")}</Badge> : null}
                    </summary>
                    <div className="mt-2">
                      <RolePermissions role={r} />
                    </div>
                  </details>
                ))}
                {canWrite && !editing ? (
                  <div>
                    <Button onClick={() => startEdit("roles")}>{t("iam.members.roles.edit")}</Button>
                  </div>
                ) : null}
              </>
            )}
          </section>

          <section aria-labelledby="member-scopes" className="flex flex-col gap-3">
            <h3 id="member-scopes" className="font-semibold">
              {t("iam.members.col.access")}
            </h3>
            {editing === "scopes" && canWrite ? (
              <MemberScopesForm
                key={member.version}
                member={member}
                onSubmit={(all, scopes) => save(() => api.setMemberScopes(member, all, scopes), "iam.members.done.scopes")}
                onCancel={() => setEditing(null)}
              />
            ) : (
              <>
                {seesAll(member) ? (
                  <p>{t(member.scope_all ? "iam.members.access.all" : "iam.members.access.owner")}</p>
                ) : member.scopes.length === 0 ? (
                  <p className="text-muted">{t("iam.members.access.none")}</p>
                ) : (
                  <ul className="list-disc pl-5">
                    {member.scopes.map((s) => (
                      <li key={scopeKey(s)}>{scopeLabel(s)}</li>
                    ))}
                  </ul>
                )}
                {canWrite && !editing ? (
                  <div>
                    <Button onClick={() => startEdit("scopes")}>{t("iam.members.scopes.edit")}</Button>
                  </div>
                ) : null}
              </>
            )}
          </section>

          <Dialog open={suspending} onOpenChange={(o) => (o || status.busy ? undefined : setSuspending(false))}>
            <DialogContent title={t("iam.members.suspend.title", { name: member.full_name })} description={t("iam.members.suspend.body")}>
              {access?.readOnly ? (
                <p role="alert" className="px-4 pt-2 text-warning">
                  {t("iam.members.suspend.read_only")}
                </p>
              ) : null}
              {status.error ? (
                <p role="alert" className="px-4 pt-2 text-danger">
                  {status.error}
                </p>
              ) : null}
              <div className="flex justify-end gap-2 p-4">
                <Button onClick={() => setSuspending(false)} disabled={status.busy}>
                  {t("common.cancel")}
                </Button>
                <Button
                  variant="danger"
                  disabled={status.busy || checking || !canEdit}
                  onClick={() => void status.run(() => changeStatus(() => api.suspend(member.id), "iam.members.done.suspend"))}
                >
                  {t("iam.members.suspend")}
                </Button>
              </div>
            </DialogContent>
          </Dialog>
        </div>
      )}
    </section>
  );
}

/** Anggota tenant (CORE-IAM-01/05): role, akses data, dan status. Backend otoritatif atas izin dan anti-eskalasi. */
export default function IamMembers() {
  const { t } = useI18n();
  const { api: client } = useAuth();
  const api = useMemo(() => createIamApi(client), [client]);
  const id = new URLSearchParams(useRouter().search).get("id");
  const [filter, setFilter] = useState<Filter>({ q: "", status: "" }); // bertahan saat kembali dari detail
  return (
    <div>
      <h1 className="text-xl font-semibold">{t("iam.members.title")}</h1>
      <p className="text-muted">{t("iam.members.intro")}</p>
      {id ? (
        <MemberDetail key={id} api={api} id={id} />
      ) : (
        <>
          <InvitationsPanel api={api} />
          <MemberList api={api} filter={filter} onFilter={setFilter} />
        </>
      )}
    </div>
  );
}
