import { Button, Input } from "@erp/ui";
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useI18n } from "../i18n-context";
import type { IamApi, InvitationCreate } from "./api";
import { RolePicker } from "./RolePicker";
import { hasPendingScope, ScopePicker } from "./ScopePicker";
import type { ScopeValue } from "./ScopePicker";
import { useSubmit } from "./useSubmit";

/** Undang anggota: email, role, akses data, dan cara menyampaikannya. */
export function InviteForm({ api, onSubmit, onCancel }: { api: IamApi; onSubmit: (body: InvitationCreate) => Promise<void>; onCancel: () => void }) {
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const [roles, setRoles] = useState<string[]>([]);
  const [scope, setScope] = useState<ScopeValue>({ all: false, rows: [], pending: "" });
  const [sendEmail, setSendEmail] = useState(true);
  const { busy, error, setError, clear, run } = useSubmit();
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    // Cek ringan; aturan lengkapnya di server.
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) setError(t("iam.invites.err.email"));
    else if (hasPendingScope(scope)) setError(t("iam.members.scopes.err.pending"));
    else void run(() => onSubmit({ email: email.trim(), role_ids: roles, scope_all: scope.all, scopes: scope.all ? [] : scope.rows, send_email: sendEmail }));
  };
  return (
    <form className="my-3 flex flex-col gap-4 rounded-lg border border-border p-4" onSubmit={submit} noValidate aria-label={t("iam.invites.new")}>
      <div className="flex flex-col gap-1 sm:max-w-sm">
        <label htmlFor="invite-email">{t("auth.email")}</label>
        <Input ref={first} id="invite-email" type="email" autoComplete="off" maxLength={254} required value={email} onChange={(e) => setEmail(e.target.value)} />
      </div>
      <fieldset className="flex flex-col gap-3">
        <legend className="mb-2 font-semibold">{t("iam.members.col.roles")}</legend>
        <RolePicker api={api} value={roles} onChange={setRoles} />
      </fieldset>
      <fieldset className="flex flex-col gap-3">
        <legend className="mb-2 font-semibold">{t("iam.members.col.access")}</legend>
        <ScopePicker
          value={scope}
          onChange={(next) => {
            setScope(next);
            clear();
          }}
        />
      </fieldset>
      <div>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={sendEmail} onChange={(e) => setSendEmail(e.target.checked)} />
          {t("iam.invites.send_email")}
        </label>
        <p className="mt-1 text-sm text-muted">{t("iam.invites.send_hint")}</p>
      </div>
      {error ? (
        <p role="alert" className="text-danger">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" disabled={busy}>
          {t("iam.invites.submit")}
        </Button>
        <Button onClick={onCancel} disabled={busy}>
          {t("common.cancel")}
        </Button>
      </div>
    </form>
  );
}
