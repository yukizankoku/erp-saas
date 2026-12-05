import { Suspense } from "react";

import { I18nProvider, useI18n } from "./i18n-context";
import { renderRoute } from "./routes";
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

export function App() {
  return (
    <I18nProvider>
      <RouterProvider>
        <AppShell>
          <Routes />
        </AppShell>
      </RouterProvider>
    </I18nProvider>
  );
}
