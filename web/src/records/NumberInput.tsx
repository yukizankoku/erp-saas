import { Input } from "@erp/ui";
import type { ComponentProps } from "react";
import { useId, useState } from "react";

import { useI18n } from "../i18n-context";
import { editableDecimal, formatDecimal, readDecimal, UNREADABLE } from "./decimal";

type Props = Omit<ComponentProps<typeof Input>, "value" | "onChange" | "type"> & {
  /** Canonical decimal, "" or `?<typed text>` when unreadable. */
  value: string;
  onChange: (value: string) => void;
  /** No surrounding form validation: report unreadable input here. */
  selfError?: boolean;
};

/** Decimal input in the user's number format; shows how the text is read before it is saved. */
export function NumberInput({ value, onChange, onBlur, selfError, "aria-describedby": describedBy, ...rest }: Props) {
  const { t, locale } = useI18n();
  const noteId = useId();
  /** Text as typed, valid only while it still stands for `value` in this language. */
  const [typed, setTyped] = useState<{ text: string; value: string; locale: string } | null>(null);
  const [left, setLeft] = useState(true);
  const unreadable = value.startsWith(UNREADABLE);
  const plain = unreadable ? value.slice(1) : editableDecimal(value, locale);
  const shown = typed && typed.value === value && typed.locale === locale ? typed.text : plain;
  const readAs = formatDecimal(value, locale);
  const failed = selfError && unreadable && left;
  const note = failed ? t("validation.number")
    : !unreadable && !rest.disabled && (readAs !== shown || plain !== shown) ? t("records.number.read_as", { value: readAs }) : "";
  return (
    <div className="min-w-0 flex-1">
      <Input inputMode="decimal" autoComplete="off" {...rest} value={shown}
        aria-invalid={failed || rest["aria-invalid"] || undefined}
        aria-describedby={[describedBy, note && noteId].filter(Boolean).join(" ") || undefined}
        onChange={(e) => {
          const text = e.target.value;
          const next = readDecimal(text, locale) ?? UNREADABLE + text;
          setTyped({ text, value: next, locale });
          setLeft(false);
          onChange(next);
        }}
        onBlur={(e) => {
          if (!unreadable) setTyped(null); // reformat to the interpreted number
          setLeft(true);
          onBlur?.(e);
        }} />
      <p id={noteId} aria-live="polite" className={failed ? "mt-1 text-danger" : note ? "mt-1 text-muted" : undefined}>{note}</p>
    </div>
  );
}
