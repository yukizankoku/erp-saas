import { Button } from "@erp/ui";
import { Suspense, useEffect } from "react";

import { AuthProvider, useAuth } from "./auth/AuthProvider";
import { INVITE_PATH } from "./auth/inviteToken";
import { isAuthPath, loginUrl, safeNext } from "./auth/safeNext";
import { SIGNUP_PATH } from "./auth/signupToken";
import { I18nProvider, useI18n } from "./i18n-context";
import { isOpenDevRoute, renderRoute } from "./routes";
import { RouterProvider, useRouter } from "./router";
import { AppShell } from "./shell/AppShell";

/** Halaman dari tautan email: tetap dibuka walau sudah masuk atau belum memilih tenant. */
const STAY_PATHS: readonly string[] = ["/reset-password", "/forgot-password", INVITE_PATH, SIGNUP_PATH];

function Routes() {
  const { path } = useRouter();
  const { t } = useI18n();
  return (
    <Suspense fallback={<p role="status" className="text-muted">{t("page.loading")}</p>}>
      {renderRoute(path)}
    </Suspense>
  );
}

/** Penjaga rute: halaman auth tanpa shell; halaman aplikasi butuh sesi, jika tidak → login (+ `next`). */
function Gate() {
  const { path, search, navigate } = useRouter();
  const { status, tenantResolved, tenantSelectionRequired, tenantLoadFailed, retryTenants, logout, tenantEpoch, activeTenantId, user } = useAuth();
  const { t } = useI18n();
  const authPage = isAuthPath(path);
  const open = isOpenDevRoute(path);

  const redirectToLogin = !authPage && !open && status === "anonymous";
  const next = safeNext(new URLSearchParams(search).get("next"));
  const pickerPage = path === "/select-tenant";
  const mustPick = status === "authenticated" && tenantSelectionRequired;
  const redirectToPicker = mustPick && !pickerPage && !STAY_PATHS.includes(path);
  // Pemilih hanya bermakna saat memang perlu memilih; selain itu kembali ke tujuan.
  const leavePicker = pickerPage && status === "authenticated" && tenantResolved && !tenantSelectionRequired;
  const redirectHome = authPage && status === "authenticated" && !mustPick && !STAY_PATHS.includes(path);

  useEffect(() => {
    if (redirectToLogin) navigate(loginUrl(path + search), { replace: true });
    else if (redirectToPicker) navigate(`/select-tenant${path + search === "/" ? "" : `?next=${encodeURIComponent(safeNext(path + search))}`}`, { replace: true });
    else if (redirectHome || leavePicker) navigate(next, { replace: true });
  }, [redirectToLogin, redirectToPicker, redirectHome, leavePicker, navigate, path, search, next]);

  if (authPage) return <Routes />;
  if (pickerPage) return status === "authenticated" && mustPick ? <Routes /> : <p role="status" className="p-4 text-muted">{t("page.loading")}</p>;
  // Satu shell = satu pengguna di satu tenant. Halaman contoh tetap terbuka saat sesi berakhir, jadi harus dirakit ulang
  // supaya isian pemilik sesi tidak tertinggal (#365).
  const shellKey = `${tenantEpoch}|${user?.id ?? ""}|${activeTenantId ?? ""}`;
  if (open) {
    return (
      <AppShell key={shellKey}>
        <Routes />
      </AppShell>
    );
  }
  if (status === "authenticated" && tenantLoadFailed) {
    return (
      <div role="alert" className="p-4">
        <p className="mb-3">{t("tenant.load_failed")}</p>
        <div className="flex gap-3">
          <Button variant="primary" onClick={() => void retryTenants()}>{t("tenant.retry")}</Button>
          <Button onClick={() => void logout()}>{t("auth.logout")}</Button>
        </div>
      </div>
    );
  }
  if (status !== "authenticated" || !tenantResolved || mustPick) {
    return <p role="status" className="p-4 text-muted">{t("page.loading")}</p>;
  }
  return (
    <AppShell key={shellKey}>
      <Routes />
    </AppShell>
  );
}

export function App({ fetchFn }: { fetchFn?: typeof fetch }) {
  return (
    <I18nProvider>
      <RouterProvider>
        <AuthProvider fetchFn={fetchFn}>
          <Gate />
        </AuthProvider>
      </RouterProvider>
    </I18nProvider>
  );
}
