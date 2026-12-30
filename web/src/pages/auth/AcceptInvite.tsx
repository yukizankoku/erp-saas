import type { components } from "@erp/api-client";
import { Button } from "@erp/ui";
import { formatDateTime } from "@erp/i18n";
import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";

import { AuthLayout } from "../../auth/AuthLayout";
import { useAuth } from "../../auth/AuthProvider";
import { hasCode, useErrorMessage } from "../../auth/errors";
import { Field, FormError } from "../../auth/Field";
import { clearInviteToken, INVITE_PATH, takeInviteToken } from "../../auth/inviteToken";
import { loginUrl } from "../../auth/safeNext";
import { useSubmit } from "../../iam/useSubmit";
import { useI18n } from "../../i18n-context";
import { Link, useRouter } from "../../router";

type Offer = components["schemas"]["InvitationOfferRead"];

const isInvalid = (e: unknown) => hasCode(e, "iam.invitation_invalid");

function LoginLink({ label, next }: { label: string; next: string }) {
  return (
    <p className="mt-4 text-sm">
      <Link to={loginUrl(next)} className="text-primary underline">
        {label}
      </Link>
    </p>
  );
}

/** Keluar lalu kembali ke undangan yang sama (`logout` sendiri berakhir di halaman masuk). */
function useLeave(): () => void {
  const { logout } = useAuth();
  const { navigate } = useRouter();
  return () => void logout().then(() => navigate(INVITE_PATH, { replace: true }));
}

/** Buat akun, lalu langsung masuk dengan kata sandi yang baru diisi. Tautan yang disalin admin tidak menyebut apakah emailnya sudah punya akun (#384), jadi jalan masuk ditawarkan juga. */
function RegisterForm({ offer, token, onInvalid, onAccountExists, onRegistered }: { offer: Offer; token: string; onInvalid: () => void; onAccountExists: () => void; onRegistered: () => void }) {
  const { t } = useI18n();
  const { api, login } = useAuth();
  const { navigate } = useRouter();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [joined, setJoined] = useState(false);
  const { busy, error, setError, run } = useSubmit();

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return setError(t("auth.invite.name_required"));
    if (password !== repeat) return setError(t("auth.reset.mismatch"));
    if (password.length < 12 || password.length > 128) return setError(t("errors.auth.password_policy"));
    void run(async () => {
      try {
        await api.POST("/api/v1/iam/invitations/register", { body: { token, full_name: name.trim(), password } });
      } catch (err) {
        if (isInvalid(err)) return onInvalid();
        if (hasCode(err, "iam.invitation_account_exists")) return onAccountExists();
        if (hasCode(err, "plan.read_only")) return setError(t("auth.invite.plan_inactive"));
        throw err;
      }
      clearInviteToken();
      onRegistered();
      try {
        await login(offer.email, password);
        navigate("/", { replace: true });
      } catch {
        setPassword("");
        setRepeat("");
        setJoined(true); // sudah bergabung; tinggal masuk sendiri
      }
    });
  };
  if (joined) {
    return (
      <>
        <p role="status">{t("auth.invite.joined", { tenant: offer.tenant_name })}</p>
        <LoginLink label={t("auth.login.title")} next="/" />
      </>
    );
  }
  return (
    <form onSubmit={onSubmit} noValidate>
      <FormError message={error} />
      <Field label={t("auth.email")} type="email" name="username" autoComplete="username" readOnly value={offer.email} />
      <Field label={t("auth.invite.full_name")} name="name" autoComplete="name" maxLength={200} required value={name} onChange={(e) => setName(e.target.value)} />
      <Field label={t("auth.password")} hint={t("auth.reset.hint")} type="password" name="new_password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
      <Field label={t("auth.invite.confirm_password")} type="password" name="confirm_password" autoComplete="new-password" required value={repeat} onChange={(e) => setRepeat(e.target.value)} />
      <Button type="submit" variant="primary" className="w-full" disabled={busy}>
        {busy ? t("auth.submitting") : t("auth.invite.register")}
      </Button>
      {offer.has_account === null ? (
        <>
          <p className="mt-4 text-sm text-muted">{t("auth.invite.maybe_account")}</p>
          <LoginLink label={t("auth.invite.login")} next={INVITE_PATH} />
        </>
      ) : null}
    </form>
  );
}

/** Email yang sudah punya akun: harus masuk dengan akun itu, lalu menerima. */
function JoinPanel({ token, onInvalid }: { token: string; onInvalid: () => void }) {
  const { t } = useI18n();
  const { api, status, user, retryTenants, switchTenant } = useAuth();
  const leave = useLeave();
  const { navigate } = useRouter();
  const { busy, error, setError, run } = useSubmit();

  if (status !== "authenticated" || !user) {
    return (
      <>
        <p>{t("auth.invite.has_account")}</p>
        <LoginLink label={t("auth.invite.login")} next={INVITE_PATH} />
      </>
    );
  }
  const accept = () =>
    void run(async () => {
      let tenantId: string;
      try {
        const { data } = await api.POST("/api/v1/iam/invitations/accept", { body: { token } });
        tenantId = data!.tenant_id;
      } catch (err) {
        if (isInvalid(err)) return onInvalid();
        if (hasCode(err, "plan.read_only")) return setError(t("auth.invite.plan_inactive"));
        throw err;
      }
      clearInviteToken();
      try {
        await retryTenants(); // daftar tenant di memori belum memuat yang baru
        await switchTenant(tenantId);
      } catch {
        /* sudah bergabung; tenant bisa dipilih dari aplikasi */
      }
      navigate("/", { replace: true });
    });
  return (
    <>
      <FormError message={error} />
      <Button variant="primary" className="w-full" disabled={busy} onClick={accept}>
        {busy ? t("auth.submitting") : t("auth.invite.accept")}
      </Button>
      <p className="mt-4 text-sm text-muted">{t("auth.invite.signed_in_as", { email: user.email })}</p>
      <Button className="mt-2" disabled={busy} onClick={leave}>
        {t("auth.logout")}
      </Button>
    </>
  );
}

function Invitation({ token }: { token: string }) {
  const { t, locale, timeZone } = useI18n();
  const errorMessage = useErrorMessage();
  const { api, status, user } = useAuth();
  const leave = useLeave();
  const [offer, setOffer] = useState<Offer | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [invalid, setInvalid] = useState(token === "");
  const [accountExists, setAccountExists] = useState(false);
  const [registered, setRegistered] = useState(false); // login otomatis sesudahnya bukan alasan menampilkan "Terima undangan"

  const load = useCallback(async () => {
    if (!token) return;
    setError(null);
    try {
      const { data } = await api.POST("/api/v1/iam/invitations/lookup", { body: { token } });
      setOffer(data!);
    } catch (e) {
      if (isInvalid(e)) setInvalid(true);
      else setError(e);
    }
  }, [api, token]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const onInvalid = () => setInvalid(true);
  const other = offer !== null && status === "authenticated" && user !== null && user.email !== offer.email;
  return (
    <AuthLayout title={t("auth.invite.title")}>
      {invalid ? (
        <>
          <p role="alert">{t("errors.iam.invitation_invalid")}</p>
          <LoginLink label={t("auth.back_to_login")} next="/" />
        </>
      ) : error ? (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-danger">
          {errorMessage(error)}
          <Button onClick={() => void load()}>{t("org.retry")}</Button>
        </div>
      ) : !offer || status === "loading" ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : (
        <>
          {/* Nama tenant dan pengundang diisi pelanggan: di luar kalimat, supaya tidak bisa menyaru sebagai bagiannya. */}
          <p>{t("auth.invite.intro")}</p>
          <p className="my-1 break-words text-lg font-semibold">
            <bdi>{offer.tenant_name}</bdi>
          </p>
          <p className="break-words">
            {t("auth.invite.invited_by")} <bdi className="font-medium">{offer.invited_by_name}</bdi>
          </p>
          <p className="break-words">{t("auth.invite.for_email", { email: offer.email })}</p>
          <p className="text-sm text-muted">{t("auth.invite.unknown_sender")}</p>
          <p className="mb-4 text-sm text-muted">{t("auth.invite.expires", { date: formatDateTime(offer.expires_at, timeZone, locale) })}</p>
          {other ? (
            <>
              <p className="mb-3 text-warning">{t("auth.invite.other_account", { email: user.email })}</p>
              <Button onClick={leave}>{t("auth.logout")}</Button>
            </>
          ) : !registered && (offer.has_account || accountExists || status === "authenticated") ? (
            <JoinPanel token={token} onInvalid={onInvalid} />
          ) : (
            <RegisterForm offer={offer} token={token} onInvalid={onInvalid} onAccountExists={() => setAccountExists(true)} onRegistered={() => setRegistered(true)} />
          )}
        </>
      )}
    </AuthLayout>
  );
}

/** Terima undangan anggota (CORE-IAM-01): publik, dibuka dari email atau tautan yang disalin admin. */
export default function AcceptInvite() {
  const [token, setToken] = useState(takeInviteToken);
  useEffect(() => {
    // Tautan lain ditempel di tab yang sama: hanya fragment yang berubah, jadi halaman tidak dimuat ulang.
    const onHashChange = () => setToken((current) => takeInviteToken() || current);
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  return <Invitation key={token} token={token} />;
}
