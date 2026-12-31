import { ApiError } from "@erp/api-client";
import type { components } from "@erp/api-client";
import { formatDateTime } from "@erp/i18n";
import { Badge, Button, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useRef, useState } from "react";

import { PeriodDialog } from "../accounting/PeriodDialog";
import { fiscalMonths, fiscalYearOf, previousMonthEnd } from "../accounting/months";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";

type Periods = components["schemas"]["PeriodsRead"];

/** Tutup dan buka periode akuntansi perusahaan aktif (ACC-04). Server yang memutuskan izin dan urutannya. */
export default function AccountingPeriods() {
  const { t } = useI18n();
  const { companyId, status } = useCompany();
  return (
    <div>
      <h1 className="text-xl font-semibold">{t("menu.accounting.period")}</h1>
      {companyId ? (
        <CompanyPeriods key={companyId} companyId={companyId} />
      ) : (
        <p role="status" className="text-muted">{status === "loading" ? t("page.loading") : t("org.no_company")}</p>
      )}
    </div>
  );
}

function CompanyPeriods({ companyId }: { companyId: string }) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const [data, setData] = useState<Periods | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [year, setYear] = useState<number | null>(null);
  const [pending, setPending] = useState<{ action: "close" | "reopen"; end: string } | null>(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const { data: next } = await api.GET("/api/v1/accounting/periods", { params: { query: { company_id: companyId } } });
      if (mine !== seq.current || !next) return;
      setData(next);
      setFailure(null);
    } catch (e) {
      if (mine === seq.current) setFailure(e);
    }
  }, [api, companyId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  if (failure && !data) {
    return isForbidden(failure) ? (
      <p role="alert" className="text-danger">{t("periods.forbidden")}</p>
    ) : (
      <div role="alert" className="my-2 flex items-center gap-2 text-danger">
        {t("periods.error")}
        <Button onClick={() => void load()}>{t("periods.retry")}</Button>
      </div>
    );
  }
  if (!data) return <p role="status" className="text-muted">{t("page.loading")}</p>;

  const { locked_until: locked, closable_until: closable, fiscal_year_start_month: start } = data;
  const show = (date: string, opts: Intl.DateTimeFormatOptions) => formatDateTime(`${date}T00:00:00Z`, "UTC", locale, opts);
  const nameOf = (end: string) => show(end, { month: "long", year: "numeric" });
  const shown = year ?? fiscalYearOf(closable, start);
  const change = async (reason: string) => {
    if (!pending) return;
    try {
      const { data: next } =
        pending.action === "reopen" && locked
          ? await api.POST("/api/v1/accounting/periods/reopen", {
              body: { company_id: companyId, expected: locked, until: previousMonthEnd(pending.end), reason },
            })
          : await api.POST("/api/v1/accounting/periods/close", { body: { company_id: companyId, expected: locked, until: pending.end } });
      if (next) setData(next);
    } catch (e) {
      if (e instanceof ApiError && e.code === "record.version_conflict") void load();
      throw e;
    }
  };

  return (
    <>
      <p className="text-muted">{t("periods.intro")}</p>
      <p role="status" className="my-3 font-medium">
        {locked ? t("periods.locked", { date: show(locked, { dateStyle: "long" }) }) : t("periods.none_locked")}
      </p>
      <div className="mb-2 flex items-center gap-2">
        <Button aria-label={t("periods.previous_year")} onClick={() => setYear(shown - 1)}>←</Button>
        <h2 className="font-semibold">{t("periods.year", { year: start === 1 ? String(shown) : `${shown}/${shown + 1}` })}</h2>
        <Button aria-label={t("periods.next_year")} onClick={() => setYear(shown + 1)}>→</Button>
      </div>
      <Table>
        <thead>
          <tr>
            <Th>{t("periods.month")}</Th>
            <Th>{t("periods.status")}</Th>
            <Th>{t("periods.action")}</Th>
          </tr>
        </thead>
        <tbody>
          {fiscalMonths(shown, start).map((end) => {
            const month = nameOf(end);
            const closed = locked !== null && end <= locked;
            const ended = end <= closable;
            const action = closed ? (data.can_reopen ? "reopen" : null) : ended && data.can_close ? "close" : null;
            return (
              <tr key={end}>
                <Td>{month}</Td>
                <Td>
                  <Badge tone={closed ? "neutral" : ended ? "success" : "info"}>{t(closed ? "periods.closed" : ended ? "periods.open" : "periods.running")}</Badge>
                </Td>
                <Td>
                  {action && (
                    <Button aria-label={t(`periods.${action}.title`, { month })} onClick={() => setPending({ action, end })}>
                      {t(`periods.${action}`)}
                    </Button>
                  )}
                </Td>
              </tr>
            );
          })}
        </tbody>
      </Table>
      {pending && <PeriodDialog action={pending.action} month={nameOf(pending.end)} onConfirm={change} onClose={() => setPending(null)} />}
    </>
  );
}
