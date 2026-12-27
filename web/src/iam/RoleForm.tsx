import { ApiError } from "@erp/api-client";
import { Button, Input } from "@erp/ui";
import { useRef, useState } from "react";
import type { FormEvent } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { PermissionMenu, Role, RoleUpdate } from "./api";
import { useMenuLabel } from "./labels";

export interface RoleValues {
  name: string;
  description: string;
  permissions: string[];
}

/** Hanya field yang berubah; role Owner (`grants_all`) tidak boleh mengirim `permissions`. */
export function changedValues(role: Role, next: RoleValues): RoleUpdate {
  const same = next.permissions.length === role.permissions.length && next.permissions.every((c) => role.permissions.includes(c));
  return {
    ...(next.name !== role.name ? { name: next.name } : {}),
    ...(next.description !== role.description ? { description: next.description } : {}),
    ...(!role.grants_all && !same ? { permissions: next.permissions } : {}),
  };
}

/** Form buat (tanpa `role`) atau ubah role. Galat ditampilkan di form; `onSubmit` melempar bila gagal. */
export function RoleForm({
  role,
  menus,
  onSubmit,
  onCancel,
}: {
  role?: Role;
  menus: PermissionMenu[];
  onSubmit: (values: RoleValues) => Promise<void>;
  onCancel?: () => void;
}) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const menuLabel = useMenuLabel();
  const id = role ? "role-edit" : "role-new";
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [selected, setSelected] = useState<string[]>(role?.permissions ?? []);
  const [error, setError] = useState<string | null>(null);
  const [nameError, setNameError] = useState(false);
  const [busy, setBusy] = useState(false);
  const guard = useRef(false);

  const toggle = (code: string, on: boolean) => setSelected((prev) => (on ? [...prev, code] : prev.filter((c) => c !== code)));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (guard.current) return;
    setError(null);
    setNameError(false);
    if (!name.trim()) {
      setNameError(true);
      return;
    }
    guard.current = true;
    setBusy(true);
    try {
      await onSubmit({ name: name.trim(), description: description.trim(), permissions: selected });
      if (!role) {
        setName("");
        setDescription("");
        setSelected([]);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 422) setNameError(err.fieldErrors.some((f) => f.loc.at(-1) === "name"));
      setError(errorMessage(err));
    } finally {
      guard.current = false;
      setBusy(false);
    }
  };

  return (
    <form className="my-4 flex flex-col gap-3" onSubmit={(e) => void submit(e)} aria-labelledby={`${id}-title`} noValidate>
      <h3 id={`${id}-title`} className="font-semibold">
        {t(role ? "iam.roles.edit.title" : "iam.roles.create.title")}
      </h3>
      <div className="flex w-full flex-col gap-1 sm:w-96">
        <label htmlFor={`${id}-name`}>{t("iam.roles.field.name")}</label>
        <Input
          id={`${id}-name`}
          required
          maxLength={100}
          value={name}
          onChange={(e) => setName(e.target.value)}
          aria-invalid={nameError || undefined}
          aria-describedby={nameError ? `${id}-name-err` : undefined}
        />
        {nameError ? (
          <span id={`${id}-name-err`} className="text-danger">
            {t("iam.roles.err.name")}
          </span>
        ) : null}
      </div>
      <div className="flex w-full flex-col gap-1 sm:w-96">
        <label htmlFor={`${id}-desc`}>{t("iam.roles.field.description")}</label>
        <Input id={`${id}-desc`} maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} />
      </div>
      {role?.grants_all ? (
        <p className="text-muted">{t("iam.roles.grants_all_note")}</p>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {menus.map((m) => (
            <fieldset key={`${m.module}.${m.menu}`} className="rounded-lg border border-border p-3">
              <legend className="px-1 font-medium">{menuLabel(m.label_key)}</legend>
              {m.actions.map((action) => {
                const code = `${m.module}.${m.menu}.${action}`;
                return (
                  <label key={code} className="flex items-center gap-2">
                    <input type="checkbox" checked={selected.includes(code)} onChange={(e) => toggle(code, e.target.checked)} />
                    {t(`iam.roles.action.${action}`)}
                  </label>
                );
              })}
            </fieldset>
          ))}
        </div>
      )}
      {error ? (
        <p role="alert" className="text-danger">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={busy}>
          {t(role ? "iam.roles.save" : "iam.roles.create.submit")}
        </Button>
        {onCancel ? <Button onClick={onCancel}>{t("common.cancel")}</Button> : null}
      </div>
    </form>
  );
}
