import { Badge, Button } from "@erp/ui";
import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";

import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { IamApi, Member, Role } from "./api";
import { RolePermissions } from "./RolePermissions";
import { useSubmit } from "./useSubmit";

type Choice = Pick<Role, "id" | "name" | "template_key" | "grants_all" | "permissions">;

/** Mengganti seluruh role anggota. Isi tiap role bisa dibuka agar admin tahu izin yang sebenarnya ia berikan (ADR 0008). */
export function MemberRolesForm({ api, member, onSubmit, onCancel }: { api: IamApi; member: Member; onSubmit: (roleIds: string[]) => Promise<void>; onCancel: () => void }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [roles, setRoles] = useState<Choice[] | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [selected, setSelected] = useState<string[]>(member.roles.map((r) => r.id));
  const { busy, error, run } = useSubmit();

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setRoles(await api.allRoles());
    } catch (e) {
      setLoadError(e);
    }
  }, [api]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // Tanpa daftar role (mis. tanpa izin lihat role), role yang sudah dimiliki tetap bisa dicabut.
  const choices: Choice[] = roles ? [...roles, ...member.roles.filter((r) => !roles.some((x) => x.id === r.id))] : member.roles;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void run(() => onSubmit(selected));
  };
  return (
    <form className="flex flex-col gap-3" onSubmit={submit} aria-label={t("iam.members.roles.edit")}>
      {roles === null && loadError === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : null}
      {loadError !== null ? (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-danger">
          {isForbidden(loadError) ? t("iam.members.roles.forbidden") : errorMessage(loadError)}
          {isForbidden(loadError) ? null : <Button onClick={() => void load()}>{t("org.retry")}</Button>}
        </div>
      ) : null}
      <ul className="flex flex-col gap-2">
        {choices.map((r) => (
          <li key={r.id} className="rounded-lg border border-border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={selected.includes(r.id)}
                  onChange={(e) => setSelected((prev) => (e.target.checked ? [...prev, r.id] : prev.filter((x) => x !== r.id)))}
                />
                {r.name}
              </label>
              {r.template_key ? <Badge tone="info">{t("iam.roles.built_in")}</Badge> : null}
              {r.grants_all ? <Badge tone="warning">{t("iam.roles.all_permissions")}</Badge> : null}
            </div>
            <details className="mt-2">
              <summary className="cursor-pointer text-muted">{t("iam.members.roles.contents", { name: r.name })}</summary>
              <div className="mt-2">
                <RolePermissions role={r} />
              </div>
            </details>
          </li>
        ))}
      </ul>
      {selected.length === 0 ? <p className="text-warning">{t("iam.members.roles.none_warning")}</p> : null}
      {error ? (
        <p role="alert" className="text-danger">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={busy}>
          {t("iam.members.roles.save")}
        </Button>
        <Button onClick={onCancel} disabled={busy}>
          {t("common.cancel")}
        </Button>
      </div>
    </form>
  );
}
