import { Button } from "@erp/ui";
import { useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { FormError } from "../../auth/Field";
import { safeNext } from "../../auth/safeNext";
import { readLastTenant } from "../../auth/tenantStore";
import { useI18n } from "../../i18n-context";
import { useRouter } from "../../router";

/** Pemilih tenant sesudah login/MFA (user punya >1 tenant). Tenant terakhir (ID saja) dipra-pilih. */
export default function SelectTenant() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { tenants, switchTenant, logout, sessionNotice, user } = useAuth();
  const { navigate, search } = useRouter();
  const list = tenants ?? [];
  const last = readLastTenant(user?.id ?? "");
  const [chosen, setChosen] = useState<string>(() => (list.some((x) => x.tenant_id === last) ? last! : (list[0]?.tenant_id ?? "")));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const next = safeNext(new URLSearchParams(search).get("next"));

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!chosen) return;
    setBusy(true);
    setError(null);
    try {
      await switchTenant(chosen);
      navigate(next, { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout title={t("tenant.picker.title")}>
      {sessionNotice === "user" && <p role="status" className="mb-3 rounded-md bg-surface-2 p-2">{t("auth.user_changed_notice", { name: user?.full_name ?? "" })}</p>}
      {list.length === 0 ? (
        <p className="text-muted">{t("tenant.picker.none")}</p>
      ) : (
        <form onSubmit={onSubmit} noValidate>
          <p className="mb-3 text-muted">{t("tenant.picker.intro")}</p>
          <FormError message={error} />
          <fieldset className="mb-3 space-y-2">
            <legend className="mb-1 font-medium">{t("tenant.picker.legend")}</legend>
            {list.map((x) => (
              <label key={x.tenant_id} className="flex items-center gap-2">
                <input type="radio" name="tenant" value={x.tenant_id} checked={chosen === x.tenant_id} onChange={() => setChosen(x.tenant_id)} className="size-4" />
                <span>{x.name}</span>
              </label>
            ))}
          </fieldset>
          <Button type="submit" variant="primary" className="w-full" disabled={busy || !chosen}>
            {busy ? t("auth.submitting") : t("tenant.picker.submit")}
          </Button>
        </form>
      )}
      <p className="mt-4 text-sm">
        <button type="button" className="text-primary underline" onClick={() => void logout()}>{t("auth.logout")}</button>
      </p>
    </AuthLayout>
  );
}
