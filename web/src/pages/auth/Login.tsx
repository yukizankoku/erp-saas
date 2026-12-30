import { Button } from "@erp/ui";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { Field, FormError } from "../../auth/Field";
import { safeNext } from "../../auth/safeNext";
import { SIGNUP_PATH } from "../../auth/signupToken";
import { useI18n } from "../../i18n-context";
import { Link, useRouter } from "../../router";

export default function Login() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api, login, sessionExpired } = useAuth();
  const { navigate, search } = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const rawNext = new URLSearchParams(search).get("next");
  const next = safeNext(rawNext);
  const [signupOpen, setSignupOpen] = useState(false);
  useEffect(() => {
    // Gagal = tautan daftar tidak tampil; masuk tetap bisa.
    api.GET("/api/v1/iam/signup").then(({ data }) => setSignupOpen(data?.open === true), () => undefined);
  }, [api]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await login(email, password);
      const q = next === "/" ? "" : `?next=${encodeURIComponent(next)}`;
      navigate(result === "mfa" ? `/mfa${q}` : result === "tenant" ? `/select-tenant${q}` : next, { replace: true });
    } catch (err) {
      setError(errorMessage(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout title={t("auth.login.title")}>
      <form onSubmit={onSubmit} noValidate>
        {sessionExpired ? <p role="status" className="mb-3 text-muted">{t("auth.login.session_expired")}</p> : null}
        <FormError message={error} />
        <Field label={t("auth.email")} type="email" name="username" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field label={t("auth.password")} type="password" name="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        <Button type="submit" variant="primary" className="w-full" disabled={busy}>
          {busy ? t("auth.submitting") : t("auth.login.submit")}
        </Button>
      </form>
      <p className="mt-4 text-sm"><Link to="/forgot-password" className="text-primary underline">{t("auth.login.forgot")}</Link></p>
      {signupOpen ? <p className="mt-2 text-sm">{t("auth.login.no_account")} <Link to={SIGNUP_PATH} className="text-primary underline">{t("auth.login.signup")}</Link></p> : null}
    </AuthLayout>
  );
}
