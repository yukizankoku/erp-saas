import { Button } from "@erp/ui";
import { useState } from "react";
import type { FormEvent } from "react";

import { useI18n } from "../i18n-context";
import type { IamApi, Member } from "./api";
import { RolePicker } from "./RolePicker";
import { useSubmit } from "./useSubmit";

/** Mengganti seluruh role anggota. */
export function MemberRolesForm({ api, member, onSubmit, onCancel }: { api: IamApi; member: Member; onSubmit: (roleIds: string[]) => Promise<void>; onCancel: () => void }) {
  const { t } = useI18n();
  const [selected, setSelected] = useState<string[]>(member.roles.map((r) => r.id));
  const { busy, error, run } = useSubmit();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void run(() => onSubmit(selected));
  };
  return (
    <form className="flex flex-col gap-3" onSubmit={submit} aria-label={t("iam.members.roles.edit")}>
      <RolePicker api={api} owned={member.roles} value={selected} onChange={setSelected} />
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
