import { Select, getDensity, getTheme, setDensity, setTheme } from "@erp/ui";
import type { Density, Theme } from "@erp/ui";
import { SUPPORTED_LOCALES } from "@erp/i18n";
import type { Locale } from "@erp/i18n";
import { useState } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { Icon } from "./icons";
import { NotificationBell } from "../notifications/NotificationBell";
import { Link, useRouter } from "../router";
import { Popover } from "./Popover";

/** Data dummy sampai API tenant/company tersedia. */
export const DEMO_COMPANIES = [
  { id: "c1", name: "PT Contoh Makmur", branches: ["Pusat Jakarta", "Cabang Surabaya"] },
  { id: "c2", name: "PT Contoh Retail", branches: ["Toko Bandung", "Toko Medan"] },
];

const TIME_ZONES = ["Asia/Jakarta", "Asia/Makassar", "Asia/Jayapura", "UTC"];

export function usePrefs() {
  const [theme, setThemeState] = useState<Theme>(getTheme);
  const [density, setDensityState] = useState<Density>(getDensity);
  return {
    theme,
    density,
    toggleTheme: () => {
      const n: Theme = theme === "dark" ? "light" : "dark";
      setTheme(n);
      setThemeState(n);
    },
    toggleDensity: () => {
      const n: Density = density === "compact" ? "comfortable" : "compact";
      setDensity(n);
      setDensityState(n);
    },
  };
}
export type Prefs = ReturnType<typeof usePrefs>;

interface Props {
  prefs: Prefs;
  onOpenMenu: () => void;
  onOpenPalette: () => void;
}

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function TopBar({ prefs, onOpenMenu, onOpenPalette }: Props) {
  const { t, locale, setLocale, timeZone, setTimeZone } = useI18n();
  const zones = [...new Set([...TIME_ZONES, timeZone])];
  const auth = useOptionalAuth();
  const { navigate } = useRouter();
  const [tenantError, setTenantError] = useState<string | null>(null);
  const [switching, setSwitching] = useState(false);
  const errorMessage = useErrorMessage();
  const tenants = auth?.tenants ?? [];
  const activeTenant = tenants.find((x) => x.tenant_id === auth?.activeTenantId);

  async function changeTenant(id: string) {
    if (!auth || id === auth.activeTenantId) return;
    setSwitching(true);
    setTenantError(null);
    try {
      await auth.switchTenant(id);
      navigate("/", { replace: true });
    } catch (err) {
      setTenantError(errorMessage(err));
    } finally {
      setSwitching(false);
    }
  }
  const [companyId, setCompanyId] = useState(DEMO_COMPANIES[0]!.id);
  const company = DEMO_COMPANIES.find((c) => c.id === companyId) ?? DEMO_COMPANIES[0]!;
  const [branch, setBranch] = useState(company.branches[0]!);

  return (
    <header className="flex h-14 shrink-0 items-center gap-2 border-b border-border bg-surface px-3 md:px-4">
      <button type="button" onClick={onOpenMenu} aria-label={t("shell.menu.open")} className="grid h-ctl min-w-10 place-items-center rounded-md hover:bg-surface-2 md:hidden">
        <Icon name="menu" />
      </button>

      <div className="flex min-w-0 items-center gap-2">
        {tenants.length > 0 ? (
          <div className="flex min-w-0 flex-col">
            {tenants.length > 1 ? (
              <>
              <label className="sr-only" htmlFor="tenant-switch">{t("tenant.switch")}</label>
              <Select id="tenant-switch" value={auth?.activeTenantId ?? ""} disabled={switching} className="min-w-0 max-w-40 truncate md:max-w-56" onChange={(e) => void changeTenant(e.target.value)}>
                {activeTenant ? null : <option value="" disabled>{t("tenant.switch")}</option>}
                {tenants.map((x) => (
                  <option key={x.tenant_id} value={x.tenant_id}>{x.name}</option>
                ))}
              </Select>
              </>
            ) : (
              <span className="max-w-40 truncate font-medium md:max-w-56" title={t("tenant.active")}>{tenants[0]!.name}</span>
            )}
            {tenantError ? <span role="alert" className="text-sm text-danger">{tenantError}</span> : null}
          </div>
        ) : null}
        <label className="sr-only" htmlFor="company-switch">{t("shell.company")}</label>
        <Select
          id="company-switch"
          value={companyId}
          className="min-w-0 max-w-40 truncate md:max-w-56"
          onChange={(e) => {
            const c = DEMO_COMPANIES.find((x) => x.id === e.target.value)!;
            setCompanyId(c.id);
            setBranch(c.branches[0]!);
          }}
        >
          {DEMO_COMPANIES.map((c) => (
            <option key={c.id} value={c.id}>{c.name}</option>
          ))}
        </Select>
        <label className="sr-only" htmlFor="branch-switch">{t("shell.branch")}</label>
        <Select id="branch-switch" value={branch} onChange={(e) => setBranch(e.target.value)} className="hidden max-w-48 truncate md:block">
          {company.branches.map((b) => (
            <option key={b}>{b}</option>
          ))}
        </Select>
      </div>

      <div className="ml-auto flex items-center gap-1">
        {/* Pencarian global: placeholder yang membuka command palette. */}
        <button
          type="button"
          onClick={onOpenPalette}
          aria-label={t("shell.search.global")}
          aria-keyshortcuts="Control+K Meta+K"
          className="flex h-ctl items-center gap-2 rounded-md border border-border px-2 text-muted hover:bg-surface-2 md:w-64 md:px-3"
        >
          <Icon name="search" className="size-4" />
          <span className="hidden flex-1 truncate text-left md:inline">{t("shell.search.hint")}</span>
          <kbd className="hidden rounded border border-border px-1.5 text-xs md:inline">{isMac ? "⌘K" : "Ctrl K"}</kbd>
        </button>

        <NotificationBell />

        <Popover label={t("shell.profile")} trigger={<Icon name="user" />}>
          <p className="mb-3 font-semibold">{auth?.user?.full_name ?? "Budi Santoso"}</p>
          <div className="space-y-3">
            <label className="flex items-center justify-between gap-3">
              <span>{t("shell.theme")}: {t(prefs.theme === "dark" ? "shell.theme.dark" : "shell.theme.light")}</span>
              <input type="checkbox" role="switch" aria-label={`${t("shell.theme")}: ${t("shell.theme.dark")}`} checked={prefs.theme === "dark"} onChange={prefs.toggleTheme} className="size-5" />
            </label>
            <label className="flex items-center justify-between gap-3">
              <span>{t("shell.density")}: {t(prefs.density === "compact" ? "shell.density.compact" : "shell.density.comfortable")}</span>
              <input type="checkbox" role="switch" aria-label={`${t("shell.density")}: ${t("shell.density.compact")}`} checked={prefs.density === "compact"} onChange={prefs.toggleDensity} className="size-5" />
            </label>
            <label className="flex items-center justify-between gap-3">
              <span>{t("shell.language")}</span>
              <Select value={locale} onChange={(e) => setLocale(e.target.value as Locale)} className="w-24">
                {SUPPORTED_LOCALES.map((l) => (
                  <option key={l} value={l}>{l.toUpperCase()}</option>
                ))}
              </Select>
            </label>
            <label className="flex items-center justify-between gap-3">
              <span>{t("shell.timezone")}</span>
              <Select value={timeZone} onChange={(e) => setTimeZone(e.target.value)} className="w-40">
                {zones.map((z) => (
                  <option key={z} value={z}>{z}</option>
                ))}
              </Select>
            </label>
          </div>
          {auth?.status === "authenticated" ? (
            <div className="mt-3 flex flex-col gap-2 border-t border-border pt-3">
              <Link to="/account/sessions" className="text-primary underline">{t("auth.sessions.link")}</Link>
              <button type="button" className="text-left text-primary underline" onClick={() => void auth.logout()}>{t("auth.logout")}</button>
            </div>
          ) : null}
        </Popover>
      </div>
    </header>
  );
}
