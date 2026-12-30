import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { AnchorHTMLAttributes, MouseEvent, ReactNode } from "react";

/** Router history minimal (± 1 KB): cukup untuk lazy-load per modul; ganti bila butuh fitur lanjut. */
interface RouterValue {
  path: string;
  /** Query string (termasuk "?"), atau "" bila kosong. */
  search: string;
  navigate: (to: string, opts?: { replace?: boolean }) => void;
}
const RouterContext = createContext<RouterValue>({ path: "/", search: "", navigate: () => {} });

export function RouterProvider({ children }: { children: ReactNode }) {
  const [loc, setLoc] = useState(() => ({ path: window.location.pathname, search: window.location.search }));
  useEffect(() => {
    const onPop = () => setLoc({ path: window.location.pathname, search: window.location.search });
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const navigate = useCallback((raw: string, opts?: { replace?: boolean }) => {
    const to = raw.replace(/^\/{2,}/, "/"); // "//host/x" dibaca browser sebagai situs lain dan ditolak
    const target = new URL(to, window.location.origin);
    if (opts?.replace) window.history.replaceState(null, "", to);
    else if (to !== window.location.pathname + window.location.search) window.history.pushState(null, "", to);
    setLoc({ path: target.pathname, search: target.search });
  }, []);
  const value = useMemo(() => ({ path: loc.path, search: loc.search, navigate }), [loc, navigate]);
  return <RouterContext.Provider value={value}>{children}</RouterContext.Provider>;
}

export const useRouter = () => useContext(RouterContext);

export function Link({ to, onClick, ...props }: { to: string } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  const { navigate } = useRouter();
  const handle = (e: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(e);
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    navigate(to);
  };
  return <a href={to} onClick={handle} {...props} />;
}
