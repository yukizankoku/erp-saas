import { labelText } from "./meta";
import type { FieldMeta, Row } from "./meta";

/** Format nilai sel sesuai tipe field (uang/angka tidak diubah ke float untuk disimpan; hanya tampilan). */
export function formatValue(f: FieldMeta, v: unknown, t: (k: string) => string, locale: string): string {
  if (v === null || v === undefined || v === "") return "";
  if (Array.isArray(v)) return v.map((x) => formatValue(f, x, t, locale)).join(", ");
  switch (f.type) {
    case "money":
      return new Intl.NumberFormat(locale === "id" ? "id-ID" : "en-US", { maximumFractionDigits: 2 }).format(Number(v));
    case "boolean":
      return v === true || v === "true" ? t("common.yes") : t("common.no");
    case "select": {
      const o = f.options?.find((x) => x.value === v);
      return o ? labelText(o, t, locale) : String(v);
    }
    default:
      return String(v);
  }
}
export const isNumeric = (f: FieldMeta) => f.type === "number" || f.type === "money";

/** Teks sel untuk satu baris (reference memakai label denormalisasi). */
export function formatCell(f: FieldMeta, row: Row, t: (k: string) => string, locale: string): string {
  if (f.type === "reference" && f.ref) {
    const l = row[f.ref.labelField];
    return l === null || l === undefined || l === "" ? String(row[f.key] ?? "") : String(l);
  }
  return formatValue(f, row[f.key], t, locale);
}
