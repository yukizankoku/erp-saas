import { createContext, useCallback, useContext, useEffect, useState } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { STATIC_MENU } from "./menu";
import type { MenuNode } from "./menu";
import { fetchMenu, isMenuUnavailable } from "./menuApi";

export type MenuStatus = "loading" | "ready" | "static" | "error";

const HOME: MenuNode = { key: "home", label: "menu.home", module: "core", icon: "home", order: 0, route: "/", children: [] };

/** Halaman dev (katalog komponen, demo record) — hanya di build dev. */
const DEV_GROUP: MenuNode = {
  key: "dev", label: "menu.dev", module: "dev", icon: "gear", order: 1000, route: null,
  children: [
    { key: "catalog", label: "menu.catalog", module: "dev", icon: "gear", order: 10, route: "/_catalog", children: [] },
    { key: "records", label: "menu.records", module: "dev", icon: "gear", order: 20, route: "/_records", children: [] },
  ],
};

export function composeMenu(api: MenuNode[], dev = import.meta.env.DEV): MenuNode[] {
  const nodes = api.filter((n) => n.route !== "/");
  return [HOME, ...nodes, ...(dev ? [DEV_GROUP] : [])];
}

interface MenuValue {
  menu: MenuNode[];
  status: MenuStatus;
  /** Muat ulang menu dari server (mis. setelah modul diaktifkan/dinonaktifkan). */
  refresh?: () => void;
}

const STATIC_VALUE: MenuValue = { menu: STATIC_MENU, status: "static" };
const LOADING_VALUE: MenuValue = { menu: composeMenu([]), status: "loading" };
const MenuContext = createContext<MenuValue>(STATIC_VALUE);

export const useMenu = (): MenuValue => useContext(MenuContext);

/**
 * Menu shell dari `GET /modules/menu` untuk user yang masuk (dimuat ulang tiap ganti tenant karena
 * `AppShell` di-key `tenantEpoch`). Belum login (halaman dev terbuka) atau endpoint belum ada (404) →
 * `STATIC_MENU`. Error lain → hanya Beranda (+ dev), tanpa menebak menu yang tidak diizinkan.
 */
export function useServerMenu(): MenuValue {
  const auth = useOptionalAuth();
  const client = auth?.status === "authenticated" ? auth.api : null;
  // Hasil disimpan bersama client pemiliknya; client lain (ganti sesi) → dianggap belum dimuat.
  const [loaded, setLoaded] = useState<{ client: unknown; value: MenuValue } | null>(null);
  const [reload, setReload] = useState(0);
  const refresh = useCallback(() => setReload((n) => n + 1), []);

  useEffect(() => {
    if (!client) return;
    let alive = true;
    const done = (value: MenuValue) => {
      if (alive) setLoaded({ client, value });
    };
    fetchMenu(client).then(
      (nodes) => done({ menu: composeMenu(nodes), status: "ready" }),
      (e: unknown) => done(isMenuUnavailable(e) ? { menu: STATIC_MENU, status: "static" } : { menu: composeMenu([]), status: "error" }),
    );
    return () => {
      alive = false;
    };
  }, [client, reload]);

  if (!client) return STATIC_VALUE;
  if (loaded?.client === client) return { ...loaded.value, refresh };
  return LOADING_VALUE;
}

export const MenuProvider = MenuContext.Provider;
