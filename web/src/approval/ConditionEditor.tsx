import { Button, Input, Select } from "@erp/ui";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useI18n } from "../i18n-context";
import { useConditionChoices } from "./choices";
import {
  FIELDS,
  MAX_ROWS,
  MAX_VALUES,
  describe,
  hasGroupedAmount,
  isListOp,
  newRow,
  opsFor,
  parseText,
  toEditorMode,
  toJsonMode,
  validate,
  withField,
  withKind,
  withOp,
} from "./condition";
import type { Draft, Field, Model, Op, Row, RowErrors, ValueKind } from "./condition";

const KINDS: ValueKind[] = ["text", "integer", "boolean"];

interface Props {
  id: string;
  draft: Draft;
  onChange: (draft: Draft) => void;
  errors: RowErrors;
  /** Galat kondisi dari server atau parse JSON saat kirim. */
  error?: string;
}

function Labeled({ id, label, error, children }: { id: string; label: string; error?: string; children: (p: object) => ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id}>{label}</label>
      {children({ id, "aria-invalid": error ? true : undefined, "aria-describedby": error ? `${id}-err` : undefined })}
      {error ? (
        <span id={`${id}-err`} className="text-danger">
          {error}
        </span>
      ) : null}
    </div>
  );
}

export function ConditionEditor({ id, draft, onChange, errors, error }: Props) {
  const { t, locale } = useI18n();
  const choices = useConditionChoices();
  const [switchError, setSwitchError] = useState<string | null>(null);
  const focusId = useRef<string | null>(null);
  useEffect(() => {
    if (!focusId.current) return;
    document.getElementById(focusId.current)?.focus();
    focusId.current = null;
  });

  const { model } = draft;
  const rowId = (row: Row, part: string) => `${id}-r${row.id}-${part}`;
  const addId = `${id}-add`;
  const setModel = (next: Partial<Model>) => onChange({ ...draft, model: { ...model, ...next }, generated: null });
  const setRow = (row: Row) => setModel({ rows: model.rows.map((r) => (r.id === row.id ? row : r)) });

  const addRow = () => {
    const row = newRow();
    focusId.current = rowId(row, "field");
    setModel({ rows: [...model.rows, row], wrapped: model.wrapped || model.rows.length > 0 });
  };
  const removeRow = (index: number) => {
    const rows = model.rows.filter((_, i) => i !== index);
    const next = rows[Math.min(index, rows.length - 1)];
    focusId.current = next ? rowId(next, "field") : addId;
    setModel(rows.length ? { rows } : { rows, wrapped: false, match: "all" });
  };

  const switchTo = (mode: Draft["mode"]) => {
    if (mode === draft.mode) return;
    setSwitchError(null);
    if (mode === "json") return onChange(toJsonMode(draft));
    const res = toEditorMode(draft);
    if ("error" in res) setSwitchError(t(`approval_flows.cond.switch.${res.error}`));
    else onChange(res.draft);
  };

  const message = (key: string) => (errors[key] ? t(`approval_flows.cond.err.${errors[key]}`) : undefined);

  const valueInput = (row: Row, index: number) => {
    const v = row.values[index] ?? "";
    const inputId = rowId(row, `v${index}`);
    const label =
      row.op === "between"
        ? t(index === 0 ? "approval_flows.cond.from" : "approval_flows.cond.to")
        : isListOp(row.op)
          ? t("approval_flows.cond.value_n", { n: index + 1 })
          : t("approval_flows.cond.value");
    const set = (next: string) => setRow({ ...row, values: row.values.map((x, i) => (i === index ? next : x)) });
    // Company/cabang dipilih dari daftar bernama (#190); nilai di luar daftar tetap dapat dipilih apa adanya.
    const options = row.field === "company_id" || row.field === "branch_id" ? choices[row.field] : [];
    const known = options.find((c) => c.id === v.toLowerCase());
    return (
      <Labeled key={index} id={inputId} label={label} error={message(`${row.id}.${index}`)}>
        {(p) =>
          row.kind === "boolean" ? (
            <Select {...p} value={v} onChange={(e) => set(e.target.value)}>
              <option value="true">{t("common.yes")}</option>
              <option value="false">{t("common.no")}</option>
            </Select>
          ) : options.length ? (
            <Select {...p} value={known?.id ?? v} onChange={(e) => set(e.target.value)}>
              <option value="">{t("approval_flows.cond.pick")}</option>
              {v && !known ? <option value={v}>{v}</option> : null}
              {options.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </Select>
          ) : (
            <Input
              {...p}
              autoComplete="off"
              spellCheck={false}
              inputMode={row.field === "amount" ? "decimal" : undefined}
              placeholder={row.field === "amount" ? "50000000" : row.field === "custom" ? "OPS" : "00000000-0000-0000-0000-000000000000"}
              value={v}
              onChange={(e) => set(e.target.value)}
            />
          )
        }
      </Labeled>
    );
  };

  const rowView = (row: Row, index: number) => (
    <fieldset key={row.id} className="flex min-w-0 flex-col gap-2 rounded-md border border-border p-3">
      <legend className="px-1 font-medium">{t("approval_flows.cond.row", { n: index + 1 })}</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        <Labeled id={rowId(row, "field")} label={t("approval_flows.cond.field")}>
          {(p) => (
            <Select {...p} value={row.field} onChange={(e) => setRow(withField(row, e.target.value as Field))}>
              {FIELDS.map((f) => (
                <option key={f} value={f}>
                  {t(`approval_flows.cond.field.${f}`)}
                </option>
              ))}
            </Select>
          )}
        </Labeled>
        <Labeled id={rowId(row, "op")} label={t("approval_flows.cond.operator")}>
          {(p) => (
            <Select {...p} value={row.op} onChange={(e) => setRow(withOp(row, e.target.value as Op))}>
              {opsFor(row.field, row.kind).map((op) => (
                <option key={op} value={op}>
                  {t(`approval_flows.cond.op.${op}`)}
                </option>
              ))}
            </Select>
          )}
        </Labeled>
        {row.field === "custom" ? (
          <>
            <Labeled id={rowId(row, "key")} label={t("approval_flows.cond.key")} error={message(`${row.id}.key`)}>
              {(p) => <Input {...p} autoComplete="off" spellCheck={false} placeholder="cost_center" value={row.key} onChange={(e) => setRow({ ...row, key: e.target.value })} />}
            </Labeled>
            <Labeled id={rowId(row, "kind")} label={t("approval_flows.cond.kind")}>
              {(p) => (
                <Select {...p} value={row.kind} onChange={(e) => setRow(withKind(row, e.target.value as ValueKind))}>
                  {KINDS.map((k) => (
                    <option key={k} value={k}>
                      {t(`approval_flows.cond.kind.${k}`)}
                    </option>
                  ))}
                </Select>
              )}
            </Labeled>
          </>
        ) : null}
      </div>
      {isListOp(row.op) ? (
        <div className="flex flex-col gap-2">
          {row.values.map((_, i) => (
            <div key={i} className="flex flex-col gap-1">
              {valueInput(row, i)}
              {row.values.length > 1 ? (
                <div>
                  <Button
                    variant="ghost"
                    aria-label={t("approval_flows.cond.remove_value_n", { n: i + 1, row: index + 1 })}
                    onClick={() => {
                      focusId.current = rowId(row, `v${Math.max(0, i - 1)}`);
                      setRow({ ...row, values: row.values.filter((_, j) => j !== i) });
                    }}
                  >
                    {t("approval_flows.cond.remove_value")}
                  </Button>
                </div>
              ) : null}
            </div>
          ))}
          <div>
            <Button
              aria-label={t("approval_flows.cond.add_value_n", { row: index + 1 })}
              disabled={row.values.length >= MAX_VALUES}
              onClick={() => {
                focusId.current = rowId(row, `v${row.values.length}`);
                setRow({ ...row, values: [...row.values, row.kind === "boolean" ? "true" : ""] });
              }}
            >
              {t("approval_flows.cond.add_value")}
            </Button>
          </div>
        </div>
      ) : row.values.length ? (
        <div className="grid gap-2 sm:grid-cols-2">{row.values.map((_, i) => valueInput(row, i))}</div>
      ) : null}
      {row.field === "amount" && row.values.length ? <p className="text-muted">{t("approval_flows.cond.amount_hint")}</p> : null}
      <div>
        <Button variant="ghost" aria-label={t("approval_flows.cond.remove_row_n", { n: index + 1 })} onClick={() => removeRow(index)}>
          {t("approval_flows.cond.remove_row")}
        </Button>
      </div>
    </fieldset>
  );

  const errorId = `${id}-error`;
  return (
    <fieldset className="flex min-w-0 flex-col gap-3" aria-describedby={error ? errorId : undefined}>
      <legend className="font-medium">{t("approval_flows.condition")}</legend>
      <div role="group" aria-label={t("approval_flows.cond.mode")} className="flex gap-2">
        {(["editor", "json"] as const).map((mode) => (
          <Button key={mode} variant={draft.mode === mode ? "primary" : "secondary"} aria-pressed={draft.mode === mode} onClick={() => switchTo(mode)}>
            {t(`approval_flows.cond.mode.${mode}`)}
          </Button>
        ))}
      </div>
      {switchError ? (
        <p role="alert" className="text-danger">
          {switchError}
        </p>
      ) : null}
      {draft.mode === "json" ? (
        <>
          <Labeled id={`${id}-json`} label={t("approval_flows.route.condition")}>
            {(p) => (
              <textarea
                {...p}
                rows={4}
                spellCheck={false}
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? errorId : undefined}
                className="w-full rounded-md border border-border bg-surface px-3 py-2 font-mono text-fg aria-[invalid=true]:border-danger"
                placeholder='{"field": "amount", "op": "gt", "value": "50000000"}'
                value={draft.text}
                onChange={(e) => {
                  setSwitchError(null);
                  onChange({ ...draft, text: e.target.value });
                }}
              />
            )}
          </Labeled>
          <p className="text-muted">{t("approval_flows.route.condition_hint")}</p>
          {(() => {
            const parsed = parseText(draft.text);
            return parsed.ok && hasGroupedAmount(parsed.value) ? (
              <p role="note" className="rounded-md bg-warning-bg p-2 text-warning">
                {t("approval_flows.cond.json_grouped_warning")}
              </p>
            ) : null;
          })()}
        </>
      ) : (
        <>
          {model.rows.length === 0 ? <p className="text-muted">{t("approval_flows.cond.none")}</p> : null}
          {model.rows.length > 1 ? (
            <Labeled id={`${id}-match`} label={t("approval_flows.cond.match")}>
              {(p) => (
                <Select {...p} value={model.match} onChange={(e) => setModel({ match: e.target.value === "any" ? "any" : "all" })}>
                  <option value="all">{t("approval_flows.cond.match.all")}</option>
                  <option value="any">{t("approval_flows.cond.match.any")}</option>
                </Select>
              )}
            </Labeled>
          ) : null}
          {model.rows.map(rowView)}
          <div>
            <Button id={addId} disabled={model.rows.length >= MAX_ROWS} onClick={addRow}>
              {t("approval_flows.cond.add_row")}
            </Button>
          </div>
          {model.rows.length && Object.keys(validate(model)).length === 0 ? (
            <p className="break-words text-muted">
              {t("approval_flows.cond.preview")}: {describe(model, t, locale, choices.names)}
            </p>
          ) : null}
        </>
      )}
      {error ? (
        <p id={errorId} role="alert" className="text-danger">
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}
