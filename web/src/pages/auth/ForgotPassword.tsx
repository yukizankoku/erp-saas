import { Button } from "@erp/ui";
import { useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { Field, FormError } from "../../auth/Field";
import { useI18n } from "../../i18n-context";
import { Link } from "../../router";

export default function ForgotPassword() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api } = useAuth();
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      // Backend selalu 202; UI pun hanya punya satu pesan sukses (tanpa enumerasi akun).
      await api.POST("/api/v1/auth/password-reset/request", { body: { email } });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout title={t("auth.forgot.title")}>
      {sent ? (
        <p role="status">{t("auth.forgot.sent")}</p>
      ) : (
        <form onSubmit={onSubmit} noValidate>
          <p className="mb-3 text-muted">{t("auth.forgot.intro")}</p>
          <FormError message={error} />
          <Field label={t("auth.email")} type="email" name="username" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <Button type="submit" variant="primary" className="w-full" disabled={busy || email.trim() === ""}>
            {busy ? t("auth.submitting") : t("auth.forgot.submit")}
          </Button>
        </form>
      )}
      <p className="mt-4 text-sm"><Link to="/login" className="text-primary underline">{t("auth.back_to_login")}</Link></p>
    </AuthLayout>
  );
}
