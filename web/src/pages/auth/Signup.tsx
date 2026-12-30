import type { components } from "@erp/api-client";
import { formatDateTime } from "@erp/i18n";
import { Button, Select } from "@erp/ui";
import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { hasCode, useErrorMessage } from "../../auth/errors";
import { Field, FormError } from "../../auth/Field";
import { clearSignupToken, SIGNUP_PATH, takeSignupToken } from "../../auth/signupToken";
import { useSubmit } from "../../iam/useSubmit";
import { useI18n } from "../../i18n-context";
import { Link, useRouter } from "../../router";

type Offer = components["schemas"]["SignupOffer"];
type Industry = NonNullable<components["schemas"]["SignupComplete"]["industry"]>;

const INDUSTRIES: readonly Industry[] = ["trading", "retail_fnb", "services", "manufacturing"];
/** Tenant baru belum punya perusahaan: langkah pertama adalah membuatnya. */
const FIRST_PAGE = "/org/companies";

function LoginLink({ label }: { label?: string }) {
  const { t } = useI18n();
  return (
    <p className="mt-4 text-sm">
      <Link to="/login" className="text-primary underline">
        {label ?? t("auth.back_to_login")}
      </Link>
    </p>
  );
}

function RequestForm() {
  const { t } = useI18n();
  const { api } = useAuth();
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const { busy, error, run } = useSubmit();
  if (sent) return <p role="status">{t("auth.signup.sent")}</p>;
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      // Backend selalu 202; UI pun hanya punya satu pesan sukses (tanpa enumerasi akun).
      await api.POST("/api/v1/iam/signup", { body: { email: email.trim() } });
      setSent(true);
    });
  };
  return (
    <form onSubmit={onSubmit} noValidate>
      <p className="mb-3 text-muted">{t("auth.signup.intro")}</p>
      <FormError message={error} />
      <Field label={t("auth.email")} type="email" name="username" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
      <Button type="submit" variant="primary" className="w-full" disabled={busy || email.trim() === ""}>
        {busy ? t("auth.submitting") : t("auth.signup.request")}
      </Button>
    </form>
  );
}

function DetailsForm({ offer, token, onRefused }: { offer: Offer; token: string; onRefused: (e: unknown) => void }) {
  const { t, locale, timeZone } = useI18n();
  const { api, login } = useAuth();
  const { navigate } = useRouter();
  const industryId = useId();
  const [name, setName] = useState("");
  const [company, setCompany] = useState("");
  const [industry, setIndustry] = useState<Industry | "">("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [created, setCreated] = useState(false);
  const { busy, error, setError, run } = useSubmit();

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return setError(t("auth.invite.name_required"));
    if (!company.trim()) return setError(t("auth.signup.company_required"));
    if (password !== repeat) return setError(t("auth.reset.mismatch"));
    if (password.length < 12 || password.length > 128) return setError(t("errors.auth.password_policy"));
    void run(async () => {
      let tenantId: string;
      try {
        const { data } = await api.POST("/api/v1/iam/signup/complete", {
          body: { token, full_name: name.trim(), company_name: company.trim(), password, industry: industry || null },
        });
        tenantId = data!.tenant_id;
      } catch (err) {
        if (isRefusal(err)) return onRefused(err);
        throw err;
      }
      clearSignupToken();
      try {
        await login(offer.email, password, tenantId); // akun yang diambil alih bisa punya tenant lain
        navigate(FIRST_PAGE, { replace: true });
      } catch {
        setPassword("");
        setRepeat("");
        setCreated(true); // akun sudah ada; tinggal masuk sendiri
      }
    });
  };
  if (created) {
    return (
      <>
        <p role="status">{t("auth.signup.created")}</p>
        <LoginLink label={t("auth.login.title")} />
      </>
    );
  }
  return (
    <form onSubmit={onSubmit} noValidate>
      {/* Tautan bisa diteruskan orang lain; pemilik email inilah yang nanti menguasai akunnya. */}
      <p className="mb-2">{t("auth.signup.owner_notice", { email: offer.email })}</p>
      {offer.existing_account ? (
        <div className="mb-3 text-warning">
          <p>{t("auth.signup.existing_account")}</p>
          <Link to="/login" className="underline">
            {t("auth.signup.existing_account.login")}
          </Link>
        </div>
      ) : null}
      <p className="mb-3 text-sm text-muted">{t("auth.invite.expires", { date: formatDateTime(offer.expires_at, timeZone, locale) })}</p>
      <FormError message={error} />
      <Field label={t("auth.email")} type="email" name="username" autoComplete="username" readOnly value={offer.email} />
      <Field label={t("auth.invite.full_name")} name="name" autoComplete="name" maxLength={200} required value={name} onChange={(e) => setName(e.target.value)} />
      <Field label={t("auth.signup.company")} hint={t("auth.signup.company_hint")} name="organization" autoComplete="organization" maxLength={200} required value={company} onChange={(e) => setCompany(e.target.value)} />
      <div className="mb-3">
        <label htmlFor={industryId} className="mb-1 block font-medium">
          {t("auth.signup.industry")}
        </label>
        <Select id={industryId} value={industry} onChange={(e) => setIndustry(e.target.value as Industry | "")}>
          <option value="">{t("auth.signup.industry.none")}</option>
          {INDUSTRIES.map((code) => (
            <option key={code} value={code}>
              {t(`auth.signup.industry.${code}`)}
            </option>
          ))}
        </Select>
      </div>
      <Field label={t("auth.password")} hint={t("auth.reset.hint")} type="password" name="new_password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
      <Field label={t("auth.invite.confirm_password")} type="password" name="confirm_password" autoComplete="new-password" required value={repeat} onChange={(e) => setRepeat(e.target.value)} />
      <Button type="submit" variant="primary" className="w-full" disabled={busy}>
        {busy ? t("auth.submitting") : t("auth.signup.submit")}
      </Button>
    </form>
  );
}

/** Tautannya tidak bisa dipakai lagi; mencoba ulang dengan isian yang sama percuma. */
const isRefusal = (e: unknown) => ["iam.signup_invalid", "iam.signup_account_exists", "iam.signup_closed"].some((code) => hasCode(e, code));

function SignupContent({ token, onRestart }: { token: string; onRestart: () => void }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api, status, user, logout } = useAuth();
  const { navigate } = useRouter();
  const [open, setOpen] = useState(false);
  const [offer, setOffer] = useState<Offer | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loaded, setLoaded] = useState(false);

  const refuse = useCallback((e: unknown) => {
    // Token ini tidak berguna lagi; kunjungan berikutnya mulai dari minta tautan.
    if (hasCode(e, "iam.signup_invalid") || hasCode(e, "iam.signup_account_exists")) clearSignupToken();
    setError(e);
  }, []);
  const load = useCallback(async () => {
    setError(null);
    try {
      if (token) setOffer((await api.POST("/api/v1/iam/signup/lookup", { body: { token } })).data!);
      else setOpen((await api.GET("/api/v1/iam/signup")).data!.open);
      setLoaded(true);
    } catch (e) {
      refuse(e);
    }
  }, [api, token, refuse]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  if (error) {
    return (
      <>
        <p role="alert" className="mb-3 text-danger">{errorMessage(error)}</p>
        {hasCode(error, "iam.signup_invalid") ? (
          <Button onClick={onRestart}>{t("auth.reset.request_new")}</Button>
        ) : isRefusal(error) ? null : (
          <Button onClick={() => void load()}>{t("org.retry")}</Button>
        )}
        <LoginLink />
      </>
    );
  }
  if (!loaded || status === "loading") return <p role="status" className="text-muted">{t("page.loading")}</p>;
  // Email yang sama = login otomatis setelah akun dibuat sedang berjalan.
  if (status === "authenticated" && user && user.email !== offer?.email) {
    return (
      <>
        <p className="mb-3">{t("auth.signup.signed_in", { email: user.email })}</p>
        {/* `logout` berakhir di halaman masuk; kembali ke tautan yang sama. */}
        <Button onClick={() => void logout().then(() => navigate(SIGNUP_PATH, { replace: true }))}>{t("auth.logout")}</Button>
      </>
    );
  }
  if (offer) return <DetailsForm offer={offer} token={token} onRefused={refuse} />;
  return (
    <>
      {open ? <RequestForm /> : <p>{t("errors.iam.signup_closed")}</p>}
      <LoginLink />
    </>
  );
}

/** Pendaftaran mandiri (#26, ADR 0022): minta tautan, atau isi data dari tautan di email. */
export default function Signup() {
  const { t } = useI18n();
  const [token, setToken] = useState(takeSignupToken);
  useEffect(() => {
    // Tautan lain ditempel di tab yang sama: hanya fragment yang berubah, jadi halaman tidak dimuat ulang.
    const onHashChange = () => setToken((current) => takeSignupToken() || current);
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  const restart = () => {
    clearSignupToken();
    setToken("");
  };
  return (
    <AuthLayout title={t("auth.signup.title")}>
      <SignupContent key={token} token={token} onRestart={restart} />
    </AuthLayout>
  );
}
