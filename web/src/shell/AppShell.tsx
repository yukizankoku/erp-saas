import { initTheme } from "@erp/ui";
import { useEffect, useState } from "react";
import type { ReactNode } from "react";

import { CompanyProvider, useCompany } from "../company/CompanyContext";
import { useOptionalAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { PlanBanner } from "../plan/PlanBanner";
import { useRouter } from "../router";
import { Breadcrumb } from "./Breadcrumb";
import { CommandPalette } from "./CommandPalette";
import type { MenuNode } from "./menu";
import { MenuProvider, useServerMenu } from "./MenuContext";
import { Sidebar } from "./Sidebar";
import { TopBar, usePrefs } from "./TopBar";

try {
  initTheme();
} catch {
  /* lingkungan tanpa DOM penuh */
}

/** `menu` hanya untuk test/katalog; default = menu dari server (`useServerMenu`). */
export function AppShell(props: { children: ReactNode; menu?: MenuNode[] }) {
  const server = useServerMenu();
  const menuValue = props.menu ? { menu: props.menu, status: "ready" as const } : server;
  return (
    <MenuProvider value={menuValue}>
      <CompanyProvider>
        <Shell menu={menuValue.menu} menuReady={menuValue.status === "ready"}>{props.children}</Shell>
      </CompanyProvider>
    </MenuProvider>
  );
}

function Shell({ children, menu, menuReady }: { children: ReactNode; menu: MenuNode[]; menuReady: boolean }) {
  const { companyId } = useCompany();
  const { t } = useI18n();
  const { path } = useRouter();
  const auth = useOptionalAuth();
  const prefs = usePrefs();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((o) => !o);
      } else if (e.key === "Escape") setMobileOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    document.documentElement.lang = t("shell.lang");
  }, [t]);

  return (
    <div className="flex h-dvh overflow-hidden bg-bg text-fg">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        {t("shell.skip")}
      </a>
      <Sidebar
        menu={menu}
        collapsed={collapsed}
        onToggleCollapsed={() => setCollapsed((c) => !c)}
        mobileOpen={mobileOpen}
        onCloseMobile={() => setMobileOpen(false)}
      />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar prefs={prefs} onOpenMenu={() => setMobileOpen(true)} onOpenPalette={() => setPaletteOpen(true)} />
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 overflow-y-auto p-4 md:p-6" key={`${path}|${companyId ?? ""}`}>
          {auth?.sessionNotice ? (
            <div role="status" className="mb-3 flex items-center justify-between gap-3 rounded-md bg-surface-2 p-2">
              <span>{auth.sessionNotice === "user" ? t("auth.user_changed_notice", { name: auth.user?.full_name ?? "" }) : t("tenant.changed_notice")}</span>
              <button type="button" className="text-primary underline" onClick={auth.dismissSessionNotice}>{t("tenant.notice_dismiss")}</button>
            </div>
          ) : null}
          <PlanBanner menu={menu} menuReady={menuReady} />
          <Breadcrumb menu={menu} />
          {children}
        </main>
      </div>
      <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} menu={menu} prefs={prefs} />
    </div>
  );
}
