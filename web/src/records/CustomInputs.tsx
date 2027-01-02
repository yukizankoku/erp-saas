import { Input } from "@erp/ui";
import { useState } from "react";

import { useI18n } from "../i18n-context";
import { asMoney, fromLocalInput, toLocalInput } from "./custom";
import type { FieldMeta } from "./meta";
import { labelText } from "./meta";
import { NumberInput } from "./NumberInput";

/** Penanda isian tanggal yang belum lengkap: browser melaporkan nilai kosong, jadi tanpa ini tersimpan sebagai kosong. */
export const INCOMPLETE = "?";

interface InputProps {
  id: string;
  value: unknown;
  onChange: (v: unknown) => void;
  disabled: boolean;
  onBlur: () => void;
  "aria-invalid"?: true;
  "aria-describedby"?: string;
  "aria-required"?: true;
}

export function DateInput({ value, onChange, onBlur, type, ...rest }: InputProps & { type: "date" | "datetime" }) {
  const { timeZone } = useI18n();
  const [typed, setTyped] = useState("");
  const wire = String(value ?? "");
  const withTime = type === "datetime";
  // Yang diketik dipertahankan selama artinya sama dengan nilai tersimpan (mis. saat jam bergeser).
  const shown = !withTime ? wire : typed && fromLocalInput(typed, timeZone) === wire ? typed : toLocalInput(wire, timeZone);
  const read = (el: HTMLInputElement) => {
    setTyped(el.value);
    if (!el.value) return onChange(el.validity.badInput ? INCOMPLETE : "");
    onChange(withTime ? fromLocalInput(el.value, timeZone) : el.value);
  };
  return (
    <Input {...rest} type={withTime ? "datetime-local" : "date"} max={withTime ? "9999-12-31T23:59" : "9999-12-31"}
      value={shown === INCOMPLETE ? "" : shown} onChange={(e) => read(e.target)}
      onBlur={(e) => { if (e.target.validity.badInput) onChange(INCOMPLETE); onBlur(); }} />
  );
}

/** Nominal + mata uang; mata uang tetap dari definisi hanya ditampilkan. */
export function MoneyInput({ value, onChange, field, label, ...rest }: InputProps & { field: FieldMeta; label: string }) {
  const { t } = useI18n();
  const money = { amount: "", currency: "", ...asMoney(value) };
  return (
    <div className="flex items-start gap-2">
      <NumberInput {...rest} className="text-right tabular-nums" value={money.amount}
        onChange={(amount) => onChange({ ...money, amount })} />
      {field.currency ? <span className="py-2 text-muted">{field.currency}</span> : (
        <div className="w-20 shrink-0">
          <Input aria-label={t("records.money.currency", { label })} maxLength={3} autoComplete="off" placeholder="IDR" value={money.currency}
            disabled={rest.disabled} onBlur={rest.onBlur} aria-invalid={rest["aria-invalid"]} aria-describedby={rest["aria-describedby"]}
            onChange={(e) => onChange({ ...money, currency: e.target.value.toUpperCase() })} />
        </div>
      )}
    </div>
  );
}

/** Pilihan ganda: kelompok checkbox. Nilai tersimpan yang opsinya sudah dihapus tetap tampil agar bisa dilepas. */
export function MultiChoice({ id, value, onChange, field, disabled, onBlur, labelledBy, "aria-describedby": describedBy }: InputProps & { field: FieldMeta; labelledBy: string }) {
  const { t, locale } = useI18n();
  const chosen = Array.isArray(value) ? (value as string[]) : [];
  const options = (field.options ?? []).map((o) => ({ value: o.value, text: labelText(o, t, locale) }));
  const stale = chosen.filter((v) => !options.some((o) => o.value === v)).map((v) => ({ value: v, text: v }));
  return (
    <div id={id} role="group" aria-labelledby={labelledBy} aria-describedby={describedBy} onBlur={onBlur}
      className="max-h-48 overflow-auto rounded-md border border-border px-3 py-2">
      {[...options, ...stale].map((o) => (
        <label key={o.value} className="flex items-center gap-2 py-0.5">
          <input type="checkbox" disabled={disabled} checked={chosen.includes(o.value)}
            onChange={(e) => onChange(e.target.checked ? [...chosen, o.value] : chosen.filter((v) => v !== o.value))} />
          {o.text}
        </label>
      ))}
    </div>
  );
}
