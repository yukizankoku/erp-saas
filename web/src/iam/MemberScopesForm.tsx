import { Button } from "@erp/ui";
import { useState } from "react";
import type { FormEvent } from "react";

import { useI18n } from "../i18n-context";
import type { Member, MemberScope } from "./api";
import { hasPendingScope, ScopePicker } from "./ScopePicker";
import type { ScopeValue } from "./ScopePicker";
import { useSubmit } from "./useSubmit";

/** Mengganti seluruh akses data anggota. */
export function MemberScopesForm({ member, onSubmit, onCancel }: { member: Member; onSubmit: (scopeAll: boolean, scopes: MemberScope[]) => Promise<void>; onCancel: () => void }) {
  const { t } = useI18n();
  const [value, setValue] = useState<ScopeValue>({ all: member.scope_all, rows: member.scopes, pending: "" });
  const { busy, error, setError, clear, run } = useSubmit();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (hasPendingScope(value)) setError(t("iam.members.scopes.err.pending"));
    else void run(() => onSubmit(value.all, value.rows));
  };
  return (
    <form className="flex flex-col gap-3" onSubmit={submit} aria-label={t("iam.members.scopes.edit")}>
      <ScopePicker
        value={value}
        onChange={(next) => {
          setValue(next);
          clear();
        }}
      />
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
