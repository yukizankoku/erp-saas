import { ApiError, GENERIC_ERROR_KEY } from "@erp/api-client";
import { catalogs } from "@erp/i18n";

import { useI18n } from "../i18n-context";

/** Pesan terjemahan untuk error API; kode tak dikenal / error jaringan → pesan generik. */
export function useErrorMessage(): (e: unknown) => string {
  const { t } = useI18n();
  return (e) => {
    const key = e instanceof ApiError ? e.i18nKey : GENERIC_ERROR_KEY;
    return t(key in catalogs.id ? key : GENERIC_ERROR_KEY);
  };
}
