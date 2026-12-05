import { resolveLocale, t } from "@erp/i18n";

import { APP_NAME } from "./config";

export function App() {
  // Preferensi user/company belum tersedia di Fase 0: pakai bahasa browser bila id/en, selain itu id.
  const locale = resolveLocale(navigator.language.slice(0, 2));
  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="flex h-14 items-center border-b border-slate-200 bg-white px-4">
        <span className="font-semibold">{APP_NAME}</span>
      </header>
      <main className="p-6">
        <h1 className="text-xl font-semibold">{t("app.welcome", { name: APP_NAME }, locale)}</h1>
        <p className="mt-2 text-sm text-slate-600">{t("app.skeleton", undefined, locale)}</p>
      </main>
    </div>
  );
}
