import { ApiError } from "@erp/api-client";
import { Badge, Button, Dialog, DialogClose, DialogContent, Input, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { DOC_TYPE_RE, createNumberingApi } from "../numbering/api";
import type { Series } from "../numbering/api";
import { SeriesForm } from "../numbering/SeriesForm";
import { createBranchApi, listAllBranches } from "../org/api";
import type { Branch } from "../org/api";
import { useDebouncedValue } from "../org/useDebouncedValue";
import { isForbidden } from "../recycle/api";

const PAGE_SIZE = 50;

/** Seri penomoran dokumen (CORE-SEQ-01) untuk company aktif. Backend otoritatif atas izin dan scope. */
export default function Numbering() {
  const { t } = useI18n();
  const { companyId, companies, status } = useCompany();
  if (!companyId) {
    return (
      <div>
        <h1 className="text-xl font-semibold">{t("numbering.title")}</h1>
        <p role="status" className="text-muted">
          {status === "loading" ? t("page.loading") : t("org.no_company")}
        </p>
      </div>
    );
  }
  const company = companies.find((c) => c.id === companyId);
  // `key`: ganti company → seluruh state (filter, form, daftar) mulai dari awal.
  const code = company?.code ?? companyId.slice(0, 8);
  return <CompanySeries key={companyId} companyId={companyId} companyCode={code} companyName={company ? `${code} — ${company.legal_name}` : code} />;
}

function CompanySeries({ companyId, companyCode, companyName }: { companyId: string; companyCode: string; companyName: string }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createNumberingApi(client), [client]);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [branchId, setBranchId] = useState("");
  const [status, setStatus] = useState<"" | "active" | "inactive">("");
  const [docType, setDocType] = useState("");
  const typed = useDebouncedValue(docType.trim());
  const docFilter = DOC_TYPE_RE.test(typed) ? typed : "";
  const [items, setItems] = useState<Series[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const seq = useRef(0);
  const lastPage = useRef(1);
  const [canWrite, setCanWrite] = useState<boolean | "error" | null>(null);
  const [probe, setProbe] = useState(0);
  const [editing, setEditing] = useState<Series | null>(null);
  const [dirty, setDirty] = useState(false);
  const [pendingEdit, setPendingEdit] = useState<Series | null>(null);
  const [rowError, setRowError] = useState<string | null>(null);
  const [toggling, setToggling] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api.canConfigure(companyId).then(
      (ok) => alive && setCanWrite(ok),
      () => alive && setCanWrite("error"),
    );
    return () => {
      alive = false;
    };
  }, [api, companyId, probe]);

  useEffect(() => {
    let alive = true;
    // Tanpa izin lihat cabang (403) dropdown hanya berisi tingkat perusahaan.
    listAllBranches(createBranchApi(client), companyId).then(
      (b) => alive && setBranches(b),
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [client, companyId]);

  const load = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      lastPage.current = nextPage;
      try {
        const res = await api.list(
          { companyId, branchId, docType: docFilter, active: status ? status === "active" : undefined },
          nextPage,
          PAGE_SIZE,
        );
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setState("ok");
      } catch (e) {
        if (mine !== seq.current) return;
        setState(isForbidden(e) ? "forbidden" : "error");
        setItems((prev) => prev ?? []);
      }
    },
    [api, companyId, branchId, docFilter, status],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(1);
  }, [load]);

  const branchLabel = (id: string | null): string => {
    if (!id) return t("numbering.all_branches");
    const b = branches.find((x) => x.id === id);
    return b ? `${b.code} — ${b.name}` : id.slice(0, 8);
  };
  const replace = (row: Series) => {
    setItems((prev) => prev?.map((x) => (x.id === row.id ? row : x)) ?? prev);
    setEditing((prev) => (prev?.id === row.id ? row : prev));
  };

  const toggle = async (row: Series) => {
    setRowError(null);
    setToggling(row.id);
    try {
      replace(await api.update(row, { active: !row.active }));
    } catch (e) {
      if (e instanceof ApiError && e.code === "record.version_conflict") {
        setRowError(t("numbering.conflict_list"));
        await load(1);
      } else setRowError(errorMessage(e));
    } finally {
      setToggling(null);
    }
  };

  const filtered = Boolean(branchId || docFilter || status);
  const writable = canWrite === true && state !== "forbidden";

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("numbering.title")}</h1>
      <p className="text-muted">{t("numbering.intro")}</p>

      {state !== "forbidden" ? (
        <div className="my-3 flex flex-wrap items-end gap-3">
          <div className="flex w-full flex-col gap-1 sm:w-64">
            <label htmlFor="num-f-doc">{t("numbering.filter.doc_type")}</label>
            <Input
              id="num-f-doc"
              type="search"
              maxLength={64}
              autoComplete="off"
              autoCapitalize="none"
              value={docType}
              onChange={(e) => setDocType(e.target.value)}
              aria-describedby="num-f-doc-hint"
            />
          </div>
          <div className="flex w-full flex-col gap-1 sm:w-64">
            <label htmlFor="num-f-branch">{t("numbering.filter.branch")}</label>
            <Select id="num-f-branch" value={branchId} onChange={(e) => setBranchId(e.target.value)}>
              <option value="">{t("numbering.filter.all")}</option>
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.code} — {b.name}
                </option>
              ))}
            </Select>
          </div>
          <div className="flex w-full flex-col gap-1 sm:w-48">
            <label htmlFor="num-f-status">{t("numbering.col.status")}</label>
            <Select id="num-f-status" value={status} onChange={(e) => setStatus(e.target.value as typeof status)}>
              <option value="">{t("numbering.filter.all")}</option>
              <option value="active">{t("numbering.status.active")}</option>
              <option value="inactive">{t("numbering.status.inactive")}</option>
            </Select>
          </div>
          <p id="num-f-doc-hint" className="w-full text-muted">
            {t("numbering.filter.doc_type_hint")}
          </p>
          {typed && !docFilter ? (
            <p role="status" className="w-full text-danger">
              {t("numbering.filter.doc_type_invalid")}
            </p>
          ) : null}
        </div>
      ) : null}

      {state === "error" ? (
        <div role="alert" className="my-2 flex flex-wrap items-center gap-2 text-danger">
          {t("numbering.error")}
          <Button variant="secondary" onClick={() => void load(lastPage.current)}>
            {t("org.retry")}
          </Button>
        </div>
      ) : null}
      {rowError ? (
        <p role="alert" className="my-2 text-danger">
          {rowError}
        </p>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("numbering.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : (
          <p role="status" className="text-muted">
            {t(filtered ? "numbering.empty_filtered" : "numbering.empty")}
          </p>
        )
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("numbering.col.doc_type")}</Th>
              <Th>{t("numbering.col.company")}</Th>
              <Th>{t("numbering.col.branch")}</Th>
              <Th>{t("numbering.col.pattern")}</Th>
              <Th>{t("numbering.col.reset")}</Th>
              <Th>{t("numbering.col.status")}</Th>
              {writable ? <Th>{t("org.col.actions")}</Th> : null}
            </tr>
          </thead>
          <tbody>
            {items.map((s) => {
              const name = `${s.doc_type} ${branchLabel(s.branch_id)}`;
              return (
                <tr key={s.id}>
                  <Td>
                    {s.doc_type}
                    {s.device_id ? <span className="block text-muted">{t("numbering.device", { id: s.device_id })}</span> : null}
                  </Td>
                  <Td title={companyName}>{companyCode}</Td>
                  <Td>{branchLabel(s.branch_id)}</Td>
                  <Td className="min-w-48 break-all font-mono">{s.pattern}</Td>
                  <Td>{t(`numbering.reset.${s.reset_period}`)}</Td>
                  <Td>
                    <Badge tone={s.active ? "success" : "neutral"}>{t(s.active ? "numbering.status.active" : "numbering.status.inactive")}</Badge>
                  </Td>
                  {writable ? (
                    <Td>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          variant="secondary"
                          aria-label={`${t("org.edit")} ${name}`}
                          onClick={() => {
                            setRowError(null);
                            if (dirty && s.id !== editing?.id) setPendingEdit(s);
                            else setEditing(s);
                          }}
                        >
                          {t("org.edit")}
                        </Button>
                        <Button
                          variant="ghost"
                          disabled={toggling !== null}
                          aria-label={`${t(s.active ? "numbering.deactivate" : "numbering.activate")} ${name}`}
                          onClick={() => void toggle(s)}
                        >
                          {t(s.active ? "numbering.deactivate" : "numbering.activate")}
                        </Button>
                      </div>
                    </Td>
                  ) : null}
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}
      {hasMore && state !== "forbidden" ? (
        <Button className="mt-3" variant="secondary" onClick={() => void load(page + 1)}>
          {t("org.load_more")}
        </Button>
      ) : null}

      {canWrite === "error" && state !== "forbidden" ? (
        <div role="alert" className="mt-4 flex flex-wrap items-center gap-2 text-danger">
          {t("numbering.probe_error")}
          <Button
            variant="secondary"
            onClick={() => {
              setCanWrite(null);
              setProbe((n) => n + 1);
            }}
          >
            {t("org.retry")}
          </Button>
        </div>
      ) : null}
      {canWrite === false && state !== "forbidden" ? <p className="mt-4 text-muted">{t("numbering.read_only")}</p> : null}
      {writable ? (
        <SeriesForm
          key={editing?.id ?? "new"}
          api={api}
          companyId={companyId}
          companyName={companyName}
          branches={branches}
          branchLabel={branchLabel}
          editing={editing}
          onCancel={() => setEditing(null)}
          onReloaded={replace}
          onDirtyChange={setDirty}
          onSaved={(updated) => {
            if (updated) replace(updated);
            else void load(1);
          }}
        />
      ) : null}
      <Dialog open={pendingEdit !== null} onOpenChange={(open) => !open && setPendingEdit(null)}>
        <DialogContent title={t("numbering.discard.title")} description={t("numbering.discard.body")}>
          <div className="flex justify-end gap-2 p-4">
            <DialogClose asChild>
              <Button variant="secondary">{t("numbering.discard.keep")}</Button>
            </DialogClose>
            <Button
              variant="primary"
              onClick={() => {
                setEditing(pendingEdit);
                setPendingEdit(null);
              }}
            >
              {t("numbering.discard.confirm")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
