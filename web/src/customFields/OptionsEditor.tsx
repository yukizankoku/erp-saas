import { Button, Input } from "@erp/ui";

import { useI18n } from "../i18n-context";
import type { Option } from "./definition";

/** Daftar pilihan field: label id wajib, en opsional. Nilai tersimpan dibuat otomatis dan tak berubah. */
export function OptionsEditor({ value, onChange, describedBy, invalid }: { value: Option[]; onChange: (options: Option[]) => void; describedBy: string; invalid: boolean }) {
  const { t } = useI18n();
  const set = (i: number, part: Partial<Option>) => onChange(value.map((o, n) => (n === i ? { ...o, ...part } : o)));
  return (
    <fieldset className="flex flex-col gap-2 rounded-lg border border-border p-3" aria-describedby={describedBy}>
      <legend className="px-1 font-semibold">{t("custom_fields.options.title")}</legend>
      <ul className="flex flex-col gap-2">
        {value.map((o, i) => (
          <li key={i} className="flex flex-wrap items-center gap-2">
            <Input
              className="min-w-0 flex-1 basis-40"
              maxLength={120}
              aria-label={t("custom_fields.options.label_id", { n: i + 1 })}
              placeholder={t("custom_fields.lang.id")}
              aria-invalid={invalid && !o.id.trim() ? true : undefined}
              value={o.id}
              onChange={(e) => set(i, { id: e.target.value })}
            />
            <Input
              className="min-w-0 flex-1 basis-40"
              maxLength={120}
              aria-label={t("custom_fields.options.label_en", { n: i + 1 })}
              placeholder={t("custom_fields.lang.en")}
              value={o.en}
              onChange={(e) => set(i, { en: e.target.value })}
            />
            <Button variant="ghost" aria-label={t("custom_fields.options.remove", { n: i + 1 })} disabled={value.length === 1} onClick={() => onChange(value.filter((_, n) => n !== i))}>
              {t("org.delete")}
            </Button>
          </li>
        ))}
      </ul>
      <Button variant="secondary" className="self-start" disabled={value.length >= 200} onClick={() => onChange([...value, { value: "", id: "", en: "" }])}>
        {t("custom_fields.options.add")}
      </Button>
    </fieldset>
  );
}
