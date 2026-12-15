import { Button } from "@erp/ui";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { Field, FormError } from "../../auth/Field";
import { clearResetToken, takeResetToken } from "../../auth/resetToken";
import { useI18n } from "../../i18n-context";
import { Link, useRouter } from "../../router";

export default function ResetPassword() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api } = useAuth();
  const { navigate, path } = useRouter();
  // Token sudah dibuang dari URL sebelum render pertama (main.tsx → captureResetToken); di sini
  // hanya diambil sekali ke state (memori) dan dikosongkan setelah reset berhasil.
  const [token, setToken] = useState(takeResetToken);
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (window.location.search) navigate(path, { replace: true });
  }, [navigate, path]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (password !== repeat) return setError(t("auth.reset.mismatch"));
    if (password.length < 12 || password.length > 128) return setError(t("errors.auth.password_policy"));
    setBusy(true);
    try {
      await api.POST("/api/v1/auth/password-reset/confirm", { body: { token, new_password: password } });
      setDone(true);
      setToken("");
      clearResetToken();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
      setPassword("");
      setRepeat("");
    }
  }

  return (
    <AuthLayout title={t("auth.reset.title")}>
      {done ? (
        <>
          <p role="status">{t("auth.reset.done")}</p>
          <p className="mt-4 text-sm"><Link to="/login" className="text-primary underline">{t("auth.back_to_login")}</Link></p>
        </>
      ) : token === "" ? (
        <>
          <p role="alert">{t("auth.reset.no_token")}</p>
          <p className="mt-4 text-sm"><Link to="/forgot-password" className="text-primary underline">{t("auth.reset.request_new")}</Link></p>
        </>
      ) : (
        <form onSubmit={onSubmit} noValidate>
          <FormError message={error} />
          <Field label={t("auth.reset.new_password")} hint={t("auth.reset.hint")} type="password" name="new_password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
          <Field label={t("auth.reset.confirm_password")} type="password" name="confirm_password" autoComplete="new-password" required value={repeat} onChange={(e) => setRepeat(e.target.value)} />
          <Button type="submit" variant="primary" className="w-full" disabled={busy}>
            {busy ? t("auth.submitting") : t("auth.reset.submit")}
          </Button>
          {error ? <p className="mt-4 text-sm"><Link to="/forgot-password" className="text-primary underline">{t("auth.reset.request_new")}</Link></p> : null}
        </form>
      )}
    </AuthLayout>
  );
}
