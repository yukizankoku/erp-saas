import { asMoney } from "./custom";
import { labelText } from "./meta";
import type { FieldMeta, Row } from "./meta";

const tag = (locale: string) => (locale === "id" ? "id-ID" : "en-US");

/** Format nilai sel sesuai tipe field (uang/angka tidak diubah ke float untuk disimpan; hanya tampilan). */
export function formatValue(f: FieldMeta, v: unknown, t: (k: string) => string, locale: string, timeZone?: string): string {
  if (v === null || v === undefined || v === "") return "";
  if (Array.isArray(v)) return v.map((x) => formatValue(f, x, t, locale, timeZone)).join(", ");
  switch (f.type) {
    case "money": {
      const m = asMoney(v);
      // 4 = presisi kolom uang (NUMERIC(20,4)): nilai tersimpan tidak boleh tampak dibulatkan.
      const digits = { minimumFractionDigits: m ? f.scale : undefined, maximumFractionDigits: f.scale ?? 4 };
      // String diterima apa adanya (tanpa pembulatan float) oleh Intl modern.
      const text = new Intl.NumberFormat(tag(locale), digits).format((m ? m.amount : v) as number);
      return m ? `${m.currency} ${text}` : text;
    }
    case "datetime": {
      const at = new Date(String(v));
      return Number.isNaN(at.getTime()) ? String(v) : new Intl.DateTimeFormat(tag(locale), { dateStyle: "medium", timeStyle: "short", timeZone }).format(at);
    }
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
export function formatCell(f: FieldMeta, row: Row, t: (k: string) => string, locale: string, timeZone?: string): string {
  if (f.type === "reference" && f.ref) {
    const l = row[f.ref.labelField];
    return l === null || l === undefined || l === "" ? String(row[f.key] ?? "") : String(l);
  }
  return formatValue(f, row[f.key], t, locale, timeZone);
}
