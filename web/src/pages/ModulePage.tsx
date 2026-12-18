import { useI18n } from "../i18n-context";
import { useRouter } from "../router";
import { findTrail } from "../shell/menu";
import { useMenu } from "../shell/MenuContext";

/** Halaman placeholder modul bisnis (diganti halaman nyata per modul di fase berikutnya). */
export default function ModulePage() {
  const { t } = useI18n();
  const { path } = useRouter();
  const { menu } = useMenu();
  const node = findTrail(menu, path).at(-1);
  const name = node ? t(node.label) : path;
  return (
    <div>
      <h1 className="text-xl font-semibold">{name}</h1>
      <p className="mt-2 text-muted">{t("page.placeholder", { name })}</p>
    </div>
  );
}
