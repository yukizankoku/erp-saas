import { ApiError } from "@erp/api-client";
import { Button, Input, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { createBranchApi } from "../org/api";
import type { Branch } from "../org/api";
import { useDebouncedValue } from "../org/useDebouncedValue";
import { fieldErrorMap } from "../org/fieldErrors";
import { isForbidden } from "../recycle/api";
import { DeleteDialog } from "../org/DeleteDialog";

const PAGE_SIZE = 50;
type FieldKey = "code" | "name" | "address" | "timezone";
const FIELDS = ["code", "name", "address", "timezone"] as const;
const BLANK = { code: "", name: "", address: "", timezone: "" };

const zones = (): string[] => {
  try {
    return (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
  } catch {
    return [];
  }
};

/** Cabang (CORE-ORG-02): daftar + buat/ubah untuk company aktif. Backend otoritatif atas izin. */
export default function Branches() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const { companyId, status: companyStatus } = useCompany();
  const api = useMemo(() => createBranchApi(client), [client]);
  const [deleting, setDeleting] = useState<Branch | null>(null);
  const tzOptions = useMemo(() => zones(), []);
  const [items, setItems] = useState<Branch[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const seq = useRef(0);
  const lastPage = useRef(1);
  const [search, setSearch] = useState("");
  const q = useDebouncedValue(search.trim());

  const [form, setForm] = useState(BLANK);
  const [editing, setEditing] = useState<Branch | null>(null);
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    async (nextPage: number) => {
      if (!companyId) return;
      const mine = ++seq.current;
      lastPage.current = nextPage;
      try {
        const res = await api.list(companyId, nextPage, PAGE_SIZE, q);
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
    [api, companyId, q],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setItems(null);
    setEditing(null);
    setForm(BLANK);
    setSearch("");
  }, [companyId]);

  // Filter berubah (atau company ganti) → kembali ke halaman 1; daftar lama tetap tampil sampai hasil tiba.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(1);
  }, [load]);

  const setF = (k: FieldKey) => (e: { target: { value: string } }) => setForm((p) => ({ ...p, [k]: e.target.value }));
  const edit = (b: Branch) => {
    setEditing(b);
    setForm({ code: b.code, name: b.name, address: b.address, timezone: b.timezone ?? "" });
    setErrors({});
    setFormError(null);
    setSaved(false);
  };
  const reset = () => {
    setEditing(null);
    setForm(BLANK);
    setErrors({});
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!companyId) return;
    setSaved(false);
    setFormError(null);
    const next: Partial<Record<FieldKey, string>> = {};
    if (!form.code.trim()) next.code = t("org.branch.err.required");
    if (!form.name.trim()) next.name = t("org.branch.err.required");
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    const body = { code: form.code.trim(), name: form.name.trim(), address: form.address.trim(), timezone: form.timezone.trim() || null };
    setBusy(true);
    try {
      if (editing) await api.update(companyId, editing, body);
      else await api.create(companyId, body);
      setSaved(true);
      reset();
      await load(1);
    } catch (err) {
      const byField = fieldErrorMap(err, FIELDS, t("org.branch.err.invalid_field"));
      setErrors(byField);
      if (err instanceof ApiError && err.status === 403) setFormError(t("org.branch.forbidden_write"));
      else if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const fieldErr = (k: FieldKey) =>
    errors[k] ? (
      <span id={`branch-form-${k}-err`} className="text-danger">
        {errors[k]}
      </span>
    ) : null;
  const inv = (k: FieldKey) => ({ "aria-invalid": errors[k] ? true : undefined, "aria-describedby": errors[k] ? `branch-form-${k}-err` : undefined });

  if (!companyId) {
    return (
      <div>
        <h1 className="text-xl font-semibold">{t("org.branch.title")}</h1>
        <p role="status" className="text-muted">
          {companyStatus === "loading" ? t("page.loading") : t("org.no_company")}
        </p>
      </div>
    );
  }

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("org.branch.title")}</h1>
      <p className="text-muted">{t("org.branch.intro")}</p>

      <div className="my-3 flex max-w-xl flex-col gap-1">
        <label htmlFor="branch-search">{t("org.branch.search")}</label>
        <Input id="branch-search" type="search" maxLength={100} autoComplete="off" value={search} onChange={(e) => setSearch(e.target.value)} />
      </div>

      {state === "error" ? (
        <div role="alert" className="my-2 flex items-center gap-2 text-danger">
          {t("org.branch.error")}
          <Button variant="secondary" onClick={() => void load(lastPage.current)}>
            {t("org.retry")}
          </Button>
        </div>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("org.branch.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : <p role="status" className="text-muted">{t(q ? "org.branch.empty_filtered" : "org.branch.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("org.branch.col.code")}</Th>
              <Th>{t("org.branch.col.name")}</Th>
              <Th>{t("org.branch.col.address")}</Th>
              <Th>{t("org.branch.col.timezone")}</Th>
              <Th>{t("org.col.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((b) => (
              <tr key={b.id}>
                <Td>{b.code}</Td>
                <Td>{b.name}</Td>
                <Td>{b.address}</Td>
                <Td>{b.timezone ?? "—"}</Td>
                <Td>
                  <Button variant="secondary" aria-label={`${t("org.edit")} ${b.code}`} onClick={() => edit(b)}>
                    {t("org.edit")}
                  </Button>
                  <Button variant="ghost" className="ml-2" aria-label={`${t("org.delete")} ${b.code}`} onClick={() => setDeleting(b)}>
                    {t("org.delete")}
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {hasMore && state !== "forbidden" ? (
        <Button className="mt-3" variant="secondary" onClick={() => void load(page + 1)}>
          {t("org.load_more")}
        </Button>
      ) : null}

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
      <DeleteDialog
        label={deleting ? deleting.code : null}
        onClose={() => setDeleting(null)}
        onStale={() => void load(1)}
        onConfirm={async () => {
          if (!deleting || !companyId) return;
          // Versi terbaru dari daftar (dimuat ulang setelah konflik versi) → coba lagi tidak 409 terus.
          const row = items?.find((x) => x.id === deleting.id) ?? deleting;
          await api.remove(companyId, row);
          if (editing?.id === deleting.id) reset();
          await load(1);
        }}
      />
    </div>
  );
}
