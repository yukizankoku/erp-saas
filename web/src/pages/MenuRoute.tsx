import { lazy } from "react";

import { useRouter } from "../router";
import { findTrail } from "../shell/menu";
import { useMenu } from "../shell/MenuContext";
import ModulePage from "./ModulePage";
import NotFound from "./NotFound";

const ModelRecords = lazy(() => import("./ModelRecords"));

/**
 * Rute tanpa halaman khusus: bila path adalah daun menu dari server (modul aktif + izin view), buka
 * halaman generik untuk model yang disebut menu, atau placeholder bila menu tak menyebut model. Selain itu 404.
 */
export default function MenuRoute() {
  const { menu, status } = useMenu();
  const { path } = useRouter();
  const node = findTrail(menu, path).at(-1);
  if (node?.model) return <ModelRecords key={node.model} modelKey={node.model} titleKey={node.label} />;
  if (node) return <ModulePage />;
  if (status === "loading") return null;
  return <NotFound />;
}
