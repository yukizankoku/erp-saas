import { catalogs } from "@erp/i18n";

import { useI18n } from "../i18n-context";

/** `label_key` menu permission → teks; menu modul baru tanpa terjemahan tampil apa adanya. */
export function useMenuLabel(): (labelKey: string) => string {
  const { t } = useI18n();
  return (labelKey) => {
    const key = `iam.roles.menu.${labelKey}`;
    return key in catalogs.id ? t(key) : labelKey;
  };
}
