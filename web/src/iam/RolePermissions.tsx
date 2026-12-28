import { useI18n } from "../i18n-context";
import type { Role } from "./api";
import { useMenuLabel } from "./labels";

/** Urutan aksi PRD CORE-IAM-04. */
const ACTIONS = ["view", "create", "edit", "delete", "restore", "purge", "approve", "import", "export", "print", "configure"];

/** Isi role: izin dikelompokkan per menu. Hanya dari kode izin, jadi tidak butuh `iam.role.view`. */
export function RolePermissions({ role }: { role: Pick<Role, "grants_all" | "permissions"> }) {
  const { t } = useI18n();
  const menuLabel = useMenuLabel();
  if (role.grants_all) return <p>{t("iam.roles.grants_all_note")}</p>;
  if (role.permissions.length === 0) return <p className="text-muted">{t("iam.roles.no_permissions")}</p>;
  const byMenu = new Map<string, string[]>();
  for (const code of role.permissions) {
    const dot = code.lastIndexOf(".");
    const menu = code.slice(0, dot);
    byMenu.set(menu, [...(byMenu.get(menu) ?? []), code.slice(dot + 1)]);
  }
  return (
    <dl className="grid gap-3 sm:grid-cols-2">
      {[...byMenu].map(([menu, actions]) => (
        <div key={menu}>
          <dt className="font-medium">{menuLabel(menu)}</dt>
          <dd>
            {ACTIONS.filter((a) => actions.includes(a))
              .map((a) => t(`iam.roles.action.${a}`))
              .join(", ")}
          </dd>
        </div>
      ))}
    </dl>
  );
}
