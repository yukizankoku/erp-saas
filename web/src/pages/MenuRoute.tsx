import { useRouter } from "../router";
import { findTrail } from "../shell/menu";
import { useMenu } from "../shell/MenuContext";
import ModulePage from "./ModulePage";
import NotFound from "./NotFound";

/**
 * Rute tanpa chunk modul khusus: bila path adalah daun menu dari server (modul aktif + izin view),
 * tampilkan placeholder modul; selain itu 404. Halaman nyata per modul menyusul.
 */
export default function MenuRoute() {
  const { menu, status } = useMenu();
  const { path } = useRouter();
  if (findTrail(menu, path).length) return <ModulePage />;
  if (status === "loading") return null;
  return <NotFound />;
}
