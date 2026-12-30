import { ApiError, GENERIC_ERROR_KEY } from "@erp/api-client";
import { catalogs, formatBytes, formatNumber } from "@erp/i18n";
import type { Locale } from "@erp/i18n";

import { useI18n } from "../i18n-context";

/** 403 karena izin/scope. Mode baca-saja paket (`plan.read_only`) bukan soal izin: pakai `useErrorMessage`. */
export const isForbidden = (e: unknown): boolean => e instanceof ApiError && e.status === 403 && e.code !== "plan.read_only";

/** Kunci batas `details.key` → label sumber daya; kunci lain memakai pesan umum. */
const LIMIT_LABELS: Record<string, string> = {
  max_users: "plan.resource.users",
  max_companies: "plan.resource.companies",
  max_branches: "plan.resource.branches",
  max_warehouses: "plan.resource.warehouses",
  attachment_bytes: "plan.resource.attachment_bytes",
};

export const hasCode = (e: unknown, code: string): boolean => e instanceof ApiError && e.code === code;

type Translate = ReturnType<typeof useI18n>["t"];

function planLimitMessage(details: Record<string, unknown> | null, t: Translate, locale: Locale): string | null {
  if (!details) return null;
  const { key, limit, current } = details;
  if (key === "modules") return t("errors.plan.module_not_included");
  const label = typeof key === "string" && Object.hasOwn(LIMIT_LABELS, key) ? LIMIT_LABELS[key] : undefined;
  if (!label || typeof limit !== "number" || typeof current !== "number") return null;
  const show = (n: number) => (key === "attachment_bytes" ? formatBytes(n, locale) : formatNumber(n, locale));
  return t("errors.plan.limit_detail", { resource: t(label), current: show(current), limit: show(limit) });
}

/** Pesan terjemahan untuk error API; kode tak dikenal / error jaringan → pesan generik. */
export function useErrorMessage(): (e: unknown) => string {
  const { t, locale } = useI18n();
  return (e) => {
    if (e instanceof ApiError && e.code === "plan.limit_exceeded") {
      const message = planLimitMessage(e.details, t, locale);
      if (message) return message;
    }
    const key = e instanceof ApiError ? e.i18nKey : GENERIC_ERROR_KEY;
    return t(key in catalogs.id ? key : GENERIC_ERROR_KEY);
  };
}
