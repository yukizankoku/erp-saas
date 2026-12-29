import { useId } from "react";

import type { Role } from "../iam/api";
import { useI18n } from "../i18n-context";

interface Props {
  legend: string;
  toggle: string;
  hint: string;
  /** `null` = daftar peran belum ada atau tidak boleh dilihat: batasnya tampil, tetapi tidak bisa diubah. */
  roles: Role[] | null;
  /** `null` = semua peran. */
  value: string[] | null;
  onChange: (roleIds: string[] | null) => void;
}

/** Batas peran untuk melihat atau mengisi satu field kustom (ADR 0014 §7). */
export function RoleLimit({ legend, toggle, hint, roles, value, onChange }: Props) {
  const { t } = useI18n();
  const hintId = useId();
  const known = roles?.filter((r) => !r.grants_all) ?? [];
  // Peran tersimpan yang sudah dihapus tetap tampil supaya bisa dilepas.
  const gone = roles ? (value ?? []).filter((id) => !roles.some((r) => r.id === id)) : [];
  const flip = (id: string, on: boolean) => onChange(on ? [...(value ?? []), id] : (value ?? []).filter((x) => x !== id));
  return (
    <fieldset className="flex flex-col gap-2 rounded-lg border border-border p-3" aria-describedby={hintId}>
      <legend className="px-1 font-semibold">{legend}</legend>
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" disabled={roles === null} checked={value !== null} onChange={(e) => onChange(e.target.checked ? [] : null)} />
        <span>{toggle}</span>
      </label>
      {value !== null ? (
        <ul className="flex flex-col gap-1 pl-6">
          {[...known.map((r) => ({ id: r.id, name: r.name })), ...gone.map((id) => ({ id, name: t("custom_fields.roles.gone", { id: id.slice(0, 8) }) }))].map((r) => (
            <li key={r.id}>
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-1" checked={value.includes(r.id)} onChange={(e) => flip(r.id, e.target.checked)} />
                <span className="break-words">{r.name}</span>
              </label>
            </li>
          ))}
        </ul>
      ) : null}
      {value?.length === 0 ? <p className="text-warning">{t("custom_fields.roles.owner_only")}</p> : null}
      <p id={hintId} className="text-muted">
        {roles === null ? t("custom_fields.roles.unavailable") : hint}
      </p>
    </fieldset>
  );
}
