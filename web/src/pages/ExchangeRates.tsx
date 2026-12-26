import { ApiError } from "@erp/api-client";
import { Button, Input, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { createCurrencyApi, isPositiveRate } from "../currency/api";
import type { Currency, Rate, RateType } from "../currency/api";
import { useI18n } from "../i18n-context";
import { isForbidden } from "../recycle/api";

const PAGE_SIZE = 50;
const RATE_TYPES: RateType[] = ["transaction", "tax"];
type FieldKey = "from_currency" | "to_currency" | "rate_date" | "rate" | "rate_type";
const FIELDS: FieldKey[] = ["from_currency", "to_currency", "rate_date", "rate", "rate_type"];

/**
 * Kurs mata uang (CORE-CUR). Web belum punya sumber izin per user, jadi form selalu tampil
 * dan 403 dari PUT ditangani dengan pesan jelas (backend tetap otoritatif).
 */
export default function ExchangeRates() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createCurrencyApi(client), [client]);
  const [currencies, setCurrencies] = useState<Currency[]>([]);
  const [filter, setFilter] = useState({ from: "", to: "", rateType: "" as RateType | "", dateFrom: "", dateTo: "" });
  const [items, setItems] = useState<Rate[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const lastPage = useRef(1);
  const seq = useRef(0);

  const [form, setForm] = useState({ from_currency: "", to_currency: "", rate_date: "", rate: "", rate_type: "transaction" as RateType });
  const [errors, setErrors] = useState<Partial<Record<FieldKey, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.currencies().then(setCurrencies, () => undefined);
  }, [api]);

  const load = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      lastPage.current = nextPage;
      try {
        const res = await api.rates({ ...filter, page: nextPage, pageSize: PAGE_SIZE });
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setState("ok");
      } catch (e) {
        if (mine !== seq.current) return;
        setState(isForbidden(e) ? "forbidden" : "error");
        setItems((prev) => prev ?? []);
      }
    },
    [api, filter],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setItems(null);
    void load(1);
  }, [load]);

  const setF = (k: keyof typeof filter) => (e: { target: { value: string } }) => setFilter((p) => ({ ...p, [k]: e.target.value }));
  const setM = (k: FieldKey) => (e: { target: { value: string } }) => setForm((p) => ({ ...p, [k]: e.target.value }));
  const typeName = (r: string): string => (RATE_TYPES.includes(r as RateType) ? t(`rates.type.${r}`) : r);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaved(false);
    setFormError(null);
    const next: Partial<Record<FieldKey, string>> = {};
    if (!form.from_currency) next.from_currency = t("rates.err.required");
    if (!form.to_currency) next.to_currency = t("rates.err.required");
    else if (form.to_currency === form.from_currency) next.to_currency = t("rates.err.same_currency");
    if (!form.rate_date) next.rate_date = t("rates.err.required");
    if (!isPositiveRate(form.rate.trim())) next.rate = t("rates.err.rate_invalid");
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    setBusy(true);
    try {
      await api.setRate({ ...form, rate: form.rate.trim() });
      setSaved(true);
      await load(1);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) setFormError(t("rates.forbidden_write"));
      else if (err instanceof ApiError && err.status === 422) {
        const byField: Partial<Record<FieldKey, string>> = {};
        for (const fe of err.fieldErrors) {
          const k = fe.loc[fe.loc.length - 1] as FieldKey;
          if (FIELDS.includes(k)) byField[k] = t("rates.err.invalid_field");
        }
        setErrors(byField);
        if (Object.keys(byField).length === 0) setFormError(errorMessage(err));
      } else setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const options = (
    <>
      {currencies.map((c) => (
        <option key={c.code} value={c.code}>
          {c.code} — {c.name}
        </option>
      ))}
    </>
  );
  const fieldErr = (k: FieldKey) =>
    errors[k] ? (
      <span id={`rate-form-${k}-err`} className="text-danger">
        {errors[k]}
      </span>
    ) : null;
  const inv = (k: FieldKey) => ({ "aria-invalid": errors[k] ? true : undefined, "aria-describedby": errors[k] ? `rate-form-${k}-err` : undefined });

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("rates.title")}</h1>
      <p className="text-muted">{t("rates.intro")}</p>

      <div className="my-3 flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor="rf-from">{t("rates.filter.from")}</label>
          <Select id="rf-from" value={filter.from} onChange={setF("from")}>
            <option value="">{t("rates.filter.all")}</option>
            {options}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rf-to">{t("rates.filter.to")}</label>
          <Select id="rf-to" value={filter.to} onChange={setF("to")}>
            <option value="">{t("rates.filter.all")}</option>
            {options}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rf-type">{t("rates.filter.type")}</label>
          <Select id="rf-type" value={filter.rateType} onChange={setF("rateType")}>
            <option value="">{t("rates.filter.all")}</option>
            {RATE_TYPES.map((r) => (
              <option key={r} value={r}>
                {t(`rates.type.${r}`)}
              </option>
            ))}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rf-df">{t("rates.filter.date_from")}</label>
          <Input id="rf-df" type="date" value={filter.dateFrom} onChange={setF("dateFrom")} />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rf-dt">{t("rates.filter.date_to")}</label>
          <Input id="rf-dt" type="date" value={filter.dateTo} onChange={setF("dateTo")} />
        </div>
      </div>

      {state === "error" ? (
        <div role="alert" className="mb-2 flex items-center gap-2 text-danger">
          {t("rates.error")}
          <Button variant="secondary" onClick={() => void load(lastPage.current)}>
            {t("rates.retry")}
          </Button>
        </div>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("rates.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : <p className="text-muted">{t("rates.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("rates.col.date")}</Th>
              <Th>{t("rates.col.from")}</Th>
              <Th>{t("rates.col.to")}</Th>
              <Th>{t("rates.col.type")}</Th>
              <Th>{t("rates.col.rate")}</Th>
              <Th>{t("rates.col.level")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((r) => (
              <tr key={r.id}>
                <Td>{r.rate_date}</Td>
                <Td>{r.from_currency}</Td>
                <Td>{r.to_currency}</Td>
                <Td>{typeName(r.rate_type)}</Td>
                <Td className="text-right tabular-nums">{r.rate}</Td>
                <Td title={r.company_id ?? undefined}>{r.company_id ? `${t("rates.level.company")} ${r.company_id.slice(0, 8)}` : t("rates.level.tenant")}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {hasMore && state !== "forbidden" ? (
        <Button className="mt-3" variant="secondary" onClick={() => void load(page + 1)}>
          {t("rates.load_more")}
        </Button>
      ) : null}

      <form className="mt-6 flex max-w-xl flex-col gap-3" onSubmit={(e) => void submit(e)} noValidate aria-labelledby="rate-form-title">
        <h2 id="rate-form-title" className="text-lg font-semibold">
          {t("rates.form.title")}
        </h2>
        <p className="text-muted">{t("rates.form.hint")}</p>
        <div className="flex flex-col gap-1">
          <label htmlFor="rate-form-from_currency">{t("rates.form.from")}</label>
          <Select id="rate-form-from_currency" value={form.from_currency} onChange={setM("from_currency")} {...inv("from_currency")}>
            <option value="">{t("rates.form.choose")}</option>
            {options}
          </Select>
          {fieldErr("from_currency")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rate-form-to_currency">{t("rates.form.to")}</label>
          <Select id="rate-form-to_currency" value={form.to_currency} onChange={setM("to_currency")} {...inv("to_currency")}>
            <option value="">{t("rates.form.choose")}</option>
            {options}
          </Select>
          {fieldErr("to_currency")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rate-form-rate_date">{t("rates.form.date")}</label>
          <Input id="rate-form-rate_date" type="date" value={form.rate_date} onChange={setM("rate_date")} {...inv("rate_date")} />
          {fieldErr("rate_date")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rate-form-rate_type">{t("rates.form.type")}</label>
          <Select id="rate-form-rate_type" value={form.rate_type} onChange={setM("rate_type")} {...inv("rate_type")}>
            {RATE_TYPES.map((r) => (
              <option key={r} value={r}>
                {t(`rates.type.${r}`)}
              </option>
            ))}
          </Select>
          {fieldErr("rate_type")}
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="rate-form-rate">{t("rates.form.rate")}</label>
          <Input id="rate-form-rate" inputMode="decimal" autoComplete="off" value={form.rate} onChange={setM("rate")} {...inv("rate")} />
          {fieldErr("rate")}
        </div>
        {formError ? (
          <p role="alert" className="text-danger">
            {formError}
          </p>
        ) : null}
        {saved ? (
          <p role="status" className="text-success">
            {t("rates.form.saved")}
          </p>
        ) : null}
        <div>
          <Button type="submit" disabled={busy}>
            {t("common.save")}
          </Button>
        </div>
      </form>
    </div>
  );
}
