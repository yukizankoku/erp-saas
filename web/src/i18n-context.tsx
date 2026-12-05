import { resolveLocale, t as translate } from "@erp/i18n";
import type { Locale, Params } from "@erp/i18n";
import { createContext, useContext, useMemo, useState } from "react";
import type { ReactNode } from "react";

interface I18nValue {
  locale: Locale;
  setLocale: (l: Locale) => void;
  t: (key: string, params?: Params) => string;
}
const I18nContext = createContext<I18nValue>({
  locale: "id",
  setLocale: () => {},
  t: (key, params) => translate(key, params, "id"),
});

export function I18nProvider({ children }: { children: ReactNode }) {
  // Preferensi user/company belum tersedia: pakai bahasa browser bila id/en, selain itu id.
  const [locale, setLocale] = useState<Locale>(() => resolveLocale(navigator.language.slice(0, 2)));
  const value = useMemo<I18nValue>(
    () => ({ locale, setLocale, t: (key, params) => translate(key, params, locale) }),
    [locale],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export const useI18n = () => useContext(I18nContext);
