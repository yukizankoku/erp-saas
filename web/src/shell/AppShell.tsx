import { initTheme } from "@erp/ui";
import { useEffect, useState } from "react";
import type { ReactNode } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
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
export function AppShell({ children, menu: menuOverride }: { children: ReactNode; menu?: MenuNode[] }) {
  const server = useServerMenu();
  const menuValue = menuOverride ? { menu: menuOverride, status: "ready" as const } : server;
  const { menu } = menuValue;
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
    <MenuProvider value={menuValue}>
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
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 overflow-y-auto p-4 md:p-6" key={path}>
          {auth?.tenantChangedNotice ? (
            <div role="status" className="mb-3 flex items-center justify-between gap-3 rounded-md bg-surface-2 p-2">
              <span>{t("tenant.changed_notice")}</span>
              <button type="button" className="text-primary underline" onClick={auth.dismissTenantNotice}>{t("tenant.notice_dismiss")}</button>
            </div>
          ) : null}
          <Breadcrumb menu={menu} />
          {children}
        </main>
      </div>
      <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} menu={menu} prefs={prefs} />
    </div>
    </MenuProvider>
  );
}
