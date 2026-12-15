import { ApiError } from "@erp/api-client";
import { Button } from "@erp/ui";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { Field, FormError } from "../../auth/Field";
import { safeNext } from "../../auth/safeNext";
import { useI18n } from "../../i18n-context";
import { Link, useRouter } from "../../router";

export default function Mfa() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { mfaPending, verifyMfa, cancelMfa } = useAuth();
  const { navigate, search } = useRouter();
  const [recovery, setRecovery] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const next = safeNext(new URLSearchParams(search).get("next"));
  const loginTo = next === "/" ? "/login" : `/login?next=${encodeURIComponent(next)}`;

  // Tanpa tantangan di memori (mis. halaman dimuat ulang) tidak ada yang bisa diverifikasi.
  useEffect(() => {
    if (!mfaPending && !busy) navigate(loginTo, { replace: true });
  }, [mfaPending, busy, navigate, loginTo]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await verifyMfa(recovery ? { recoveryCode: value.trim() } : { code: value.trim() });
      navigate(result === "tenant" ? `/select-tenant${next === "/" ? "" : `?next=${encodeURIComponent(next)}`}` : next, { replace: true });
    } catch (err) {
      if (err instanceof ApiError && err.code === "auth.mfa_invalid_challenge") cancelMfa();
      setError(errorMessage(err));
      setValue("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout title={t("auth.mfa.title")}>
      <p className="mb-3 text-muted">{t(recovery ? "auth.mfa.intro.recovery" : "auth.mfa.intro.totp")}</p>
      <form onSubmit={onSubmit} noValidate>
        <FormError message={error} />
        <Field
          key={recovery ? "recovery" : "totp"}
          label={t(recovery ? "auth.mfa.recovery_code" : "auth.mfa.code")}
          name={recovery ? "recovery_code" : "code"}
          autoComplete="one-time-code"
          inputMode={recovery ? "text" : "numeric"}
          autoCapitalize="none"
          spellCheck={false}
          required
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
        <Button type="submit" variant="primary" className="w-full" disabled={busy || value.trim() === ""}>
          {busy ? t("auth.submitting") : t("auth.mfa.submit")}
        </Button>
      </form>
      <p className="mt-4 flex flex-col gap-2 text-sm">
        <button type="button" className="text-left text-primary underline" onClick={() => { setRecovery((r) => !r); setValue(""); setError(null); }}>
          {t(recovery ? "auth.mfa.use_totp" : "auth.mfa.use_recovery")}
        </button>
        <Link to={loginTo} onClick={cancelMfa} className="text-primary underline">{t("auth.back_to_login")}</Link>
      </p>
    </AuthLayout>
  );
}
