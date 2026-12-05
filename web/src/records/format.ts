import type { FieldMeta } from "./meta";

/** Format nilai sel sesuai tipe field (uang/angka tidak diubah ke float untuk disimpan; hanya tampilan). */
export function formatValue(f: FieldMeta, v: unknown, t: (k: string) => string, locale: string): string {
  if (v === null || v === undefined || v === "") return "";
  switch (f.type) {
    case "money":
      return new Intl.NumberFormat(locale === "id" ? "id-ID" : "en-US", { maximumFractionDigits: 2 }).format(Number(v));
    case "boolean":
      return v === true || v === "true" ? t("common.yes") : t("common.no");
    case "select": {
      const o = f.options?.find((x) => x.value === v);
      return o ? t(o.labelKey) : String(v);
    }
    default:
      return String(v);
  }
}
export const isNumeric = (f: FieldMeta) => f.type === "number" || f.type === "money";
