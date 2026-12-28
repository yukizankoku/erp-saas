import { Input } from "@erp/ui";
import { useEffect, useId, useState } from "react";
import type { KeyboardEvent } from "react";

import { useI18n } from "../i18n-context";
import type { LookupItem, LookupSource } from "./meta";

export interface LookupProps {
  id: string;
  source: LookupSource;
  /** Id terpilih + labelnya. */
  value: string;
  label: string;
  onChange: (id: string, label: string) => void;
  disabled?: boolean;
  debounceMs?: number;
  onBlur?: () => void;
  "aria-invalid"?: boolean;
  "aria-describedby"?: string;
  "aria-required"?: boolean;
}

/** Combobox aksesibel (pola ARIA 1.2 list autocomplete) dengan pencarian debounce. */
export function Lookup({ id, source, value, label, onChange, disabled, debounceMs = 250, onBlur, ...aria }: LookupProps) {
  const { t } = useI18n();
  const listId = `${useId()}-list`;
  const [text, setText] = useState<string | null>(null); // null = tidak sedang mengetik
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<{ q: string; items: LookupItem[] } | null>(null);
  const [active, setActive] = useState(0);
  const query = text ?? "";

  useEffect(() => {
    if (!open) return;
    let live = true;
    const timer = setTimeout(() => {
      source.search(query).then((items) => { if (live) { setResult({ q: query, items }); setActive(0); } })
        .catch(() => { if (live) setResult({ q: query, items: [] }); });
    }, debounceMs);
    return () => { live = false; clearTimeout(timer); };
  }, [open, query, source, debounceMs]);

  const items = result?.items ?? [];
  const expanded = open && items.length > 0;
  const loaded = open && result !== null && result.q === query;
  const close = () => { setOpen(false); setText(null); };
  // Di dalam dialog yang bisa digulir, daftar yang melewati tepi bawah harus tetap terlihat.
  const reveal = (elementId: string) => document.getElementById(elementId)?.scrollIntoView?.({ block: "nearest" });
  useEffect(() => { if (expanded) reveal(listId); }, [expanded, result, listId]);
  const move = (step: number) => {
    const next = (active + step + items.length) % items.length;
    setActive(next);
    reveal(`${listId}-${next}`);
  };
  const choose = (it: LookupItem) => { onChange(it.id, it.label); close(); };

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!open) setOpen(true);
      else if (items.length) move(1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (items.length) move(-1);
    } else if (e.key === "Enter" && open) {
      // Juga mencegah submit form selagi teks yang diketik belum menjadi pilihan.
      e.preventDefault();
      // Hasil milik teks sebelumnya tak boleh terpilih.
      const it = loaded ? items[active] : undefined;
      if (it) choose(it);
    } else if (e.key === "Escape" && open) {
      e.preventDefault();
      e.stopPropagation();
      close();
    }
  };

  return (
    <div className="relative">
      <Input
        id={id} role="combobox" autoComplete="off" disabled={disabled} readOnly={disabled}
        aria-expanded={expanded} aria-autocomplete="list" aria-haspopup="listbox"
        aria-controls={expanded ? listId : undefined}
        aria-activedescendant={expanded ? `${listId}-${active}` : undefined}
        aria-invalid={aria["aria-invalid"]} aria-describedby={aria["aria-describedby"]} aria-required={aria["aria-required"]}
        value={text ?? label} placeholder={t("records.lookup.placeholder")}
        onChange={(e) => {
          setText(e.target.value);
          setOpen(true);
          if (!e.target.value && value) onChange("", "");
        }}
        onKeyDown={onKey}
        onBlur={() => { close(); onBlur?.(); }}
      />
      {expanded && (
        <ul id={listId} role="listbox" aria-label={t("records.lookup.options")}
          className="absolute z-20 mt-1 max-h-60 w-full overflow-auto rounded-md border border-border bg-surface shadow-md">
          {items.map((it, i) => (
            <li key={it.id} id={`${listId}-${i}`} role="option" aria-selected={it.id === value}
              className={`cursor-pointer px-3 py-2 ${i === active ? "bg-surface-2" : ""}`}
              onMouseDown={(e) => e.preventDefault()} onClick={() => choose(it)} onMouseEnter={() => setActive(i)}>
              {it.label}
            </li>
          ))}
        </ul>
      )}
      <span role="status" className="sr-only">{loaded && items.length === 0 ? t("records.lookup.none") : ""}</span>
    </div>
  );
}
