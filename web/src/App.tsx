import { Suspense, useEffect } from "react";

import { AuthProvider, useAuth } from "./auth/AuthProvider";
import { isAuthPath, loginUrl, safeNext } from "./auth/safeNext";
import { I18nProvider, useI18n } from "./i18n-context";
import { isOpenDevRoute, renderRoute } from "./routes";
import { RouterProvider, useRouter } from "./router";
import { AppShell } from "./shell/AppShell";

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
  const { status } = useAuth();
  const { t } = useI18n();
  const authPage = isAuthPath(path);
  const open = isOpenDevRoute(path);

  const redirectToLogin = !authPage && !open && status === "anonymous";
  const redirectHome = authPage && status === "authenticated" && path !== "/reset-password" && path !== "/forgot-password";
  const next = safeNext(new URLSearchParams(search).get("next"));

  useEffect(() => {
    if (redirectToLogin) navigate(loginUrl(path + search), { replace: true });
    else if (redirectHome) navigate(next, { replace: true });
  }, [redirectToLogin, redirectHome, navigate, path, search, next]);

  if (authPage) return <Routes />;
  if (open) {
    return (
      <AppShell>
        <Routes />
      </AppShell>
    );
  }
  if (status !== "authenticated") {
    return <p role="status" className="p-4 text-muted">{t("page.loading")}</p>;
  }
  return (
    <AppShell>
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
