import { Button, Select } from "@erp/ui";
import { useState } from "react";
import type { FormEvent } from "react";

import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import type { Member, MemberScope } from "./api";
import { isWholeCompany, scopeKey, useCompanyUnits, useScopeLabel } from "./memberScopes";
import { useSubmit } from "./useSubmit";

/** Batas `MemberScopesUpdate` di backend. */
const MAX_SCOPES = 100;

/** Mengganti seluruh akses data anggota: semua data, atau daftar company/cabang/gudang. */
export function MemberScopesForm({ member, onSubmit, onCancel }: { member: Member; onSubmit: (scopeAll: boolean, scopes: MemberScope[]) => Promise<void>; onCancel: () => void }) {
  const { t } = useI18n();
  const { companies } = useCompany();
  const [all, setAll] = useState(member.scope_all);
  const [rows, setRows] = useState<MemberScope[]>(member.scopes);
  const [company, setCompany] = useState("");
  const [unit, setUnit] = useState("");
  const { busy, error, setError, clear, run } = useSubmit();
  const units = useCompanyUnits([company, ...rows.filter((r) => !isWholeCompany(r)).map((r) => r.company_id)].filter(Boolean));
  const label = useScopeLabel(units);
  const known = company ? units[company] : undefined;

  const add = () => {
    const [kind, id] = unit.split(":");
    const next: MemberScope = { company_id: company, branch_id: kind === "branch" ? id : null, warehouse_id: kind === "warehouse" ? id : null };
    if (!rows.some((r) => scopeKey(r) === scopeKey(next))) setRows([...rows, next]);
    setCompany("");
    setUnit("");
    clear();
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    // Pilihan yang belum ditambahkan akan hilang diam-diam bila langsung disimpan.
    if (!all && company) setError(t("iam.members.scopes.err.pending"));
    else void run(() => onSubmit(all, rows));
  };
  return (
    <form className="flex flex-col gap-3" onSubmit={submit} aria-label={t("iam.members.scopes.edit")}>
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
        {t("iam.members.scopes.all_option")}
      </label>
      {all ? null : (
        <>
          {rows.length === 0 ? (
            <p className="text-warning">{t("iam.members.scopes.none_warning")}</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {rows.map((r) => (
                <li key={scopeKey(r)} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border p-3">
                  {label(r)}
                  <Button aria-label={t("iam.members.scopes.remove_for", { label: label(r) })} onClick={() => setRows(rows.filter((x) => x !== r))}>
                    {t("iam.members.scopes.remove")}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          <fieldset className="flex flex-wrap items-end gap-3 rounded-lg border border-border p-3">
            <legend className="px-1 font-medium">{t("iam.members.scopes.add_title")}</legend>
            <div className="flex w-full flex-col gap-1 sm:w-64">
              <label htmlFor="scope-company">{t("iam.members.scopes.company")}</label>
              <Select
                id="scope-company"
                value={company}
                onChange={(e) => {
                  setCompany(e.target.value);
                  setUnit("");
                }}
              >
                <option value="">{t("iam.members.scopes.choose")}</option>
                {companies.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.legal_name}
                  </option>
                ))}
              </Select>
            </div>
            <div className="flex w-full flex-col gap-1 sm:w-64">
              <label htmlFor="scope-unit">{t("iam.members.scopes.unit")}</label>
              <Select id="scope-unit" value={unit} disabled={!company} onChange={(e) => setUnit(e.target.value)}>
                <option value="">{t("iam.members.scopes.whole_company")}</option>
                {known?.branches.length ? (
                  <optgroup label={t("iam.members.scopes.branches")}>
                    {known.branches.map((b) => (
                      <option key={b.id} value={`branch:${b.id}`}>
                        {b.name}
                      </option>
                    ))}
                  </optgroup>
                ) : null}
                {known?.warehouses.length ? (
                  <optgroup label={t("iam.members.scopes.warehouses")}>
                    {known.warehouses.map((w) => (
                      <option key={w.id} value={`warehouse:${w.id}`}>
                        {w.name}
                      </option>
                    ))}
                  </optgroup>
                ) : null}
              </Select>
            </div>
            <Button onClick={add} disabled={!company || rows.length >= MAX_SCOPES}>
              {t("iam.members.scopes.add")}
            </Button>
            {known?.partial ? <p className="w-full text-warning">{t("iam.members.scopes.partial")}</p> : null}
          </fieldset>
        </>
      )}
      {error ? (
        <p role="alert" className="text-danger">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={busy}>
          {t("iam.members.scopes.save")}
        </Button>
        <Button onClick={onCancel} disabled={busy}>
          {t("common.cancel")}
        </Button>
      </div>
    </form>
  );
}
