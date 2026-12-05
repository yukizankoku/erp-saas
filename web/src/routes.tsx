import { lazy } from "react";
import type { ComponentType, LazyExoticComponent, ReactElement } from "react";

import NotFound from "./pages/NotFound";

/** Lazy-load per modul: tiap entri jadi chunk sendiri. Kunci = segmen pertama path. */
const modules: Record<string, LazyExoticComponent<ComponentType>> = {
  sales: lazy(() => import("./modules/sales")),
  purchasing: lazy(() => import("./modules/purchasing")),
  inventory: lazy(() => import("./modules/inventory")),
  accounting: lazy(() => import("./modules/accounting")),
  settings: lazy(() => import("./modules/settings")),
  _catalog: lazy(() => import("./pages/Catalog")),
  _records: lazy(() => import("./pages/Records")),
};
const Home = lazy(() => import("./pages/Home"));

export function renderRoute(path: string): ReactElement {
  const seg = path.split("/")[1] ?? "";
  const Page = path === "/" ? Home : (modules[seg] ?? NotFound);
  return <Page />;
}
