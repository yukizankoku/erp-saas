import { useI18n } from "../i18n-context";
import { Link, useRouter } from "../router";
import { findTrail } from "./menu";
import type { MenuNode } from "./menu";

export function Breadcrumb({ menu }: { menu: MenuNode[] }) {
  const { t } = useI18n();
  const { path } = useRouter();
  const trail = path === "/" ? [] : findTrail(menu, path);
  return (
    <nav aria-label={t("shell.breadcrumb")} className="mb-4 text-muted">
      <ol className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <li>
          {trail.length ? <Link to="/" className="hover:underline">{t("menu.home")}</Link> : <span aria-current="page" className="text-fg">{t("menu.home")}</span>}
        </li>
        {trail.map((n, i) => (
          <li key={n.key} className="flex items-center gap-2">
            <span aria-hidden="true">/</span>
            {i === trail.length - 1 ? <span aria-current="page" className="text-fg">{t(n.label)}</span> : <span>{t(n.label)}</span>}
          </li>
        ))}
      </ol>
    </nav>
  );
}
