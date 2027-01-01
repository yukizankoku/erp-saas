import { formatBytes, formatDateTime, formatNumber } from "@erp/i18n";
import { Badge, Button, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../enablement/api";
import { useI18n } from "../i18n-context";
import { fetchTenantPlan } from "../plan/api";
import { DownloadData } from "../plan/DownloadData";
import type { TenantPlan } from "../plan/api";

const RESOURCES = [
  { key: "users", limit: "max_users" },
  { key: "companies", limit: "max_companies" },
  { key: "branches", limit: "max_branches" },
  { key: "warehouses", limit: "max_warehouses" },
  { key: "attachment_bytes", limit: "attachment_bytes" },
] as const;
const PLAN_CODES = ["trial", "starter", "business", "enterprise"];
const DAY_MS = 86_400_000;

/** `full` juga untuk batas 0 (tak ada ruang tersisa); perbandingan bilangan bulat tanpa pembagian. */
function usageLevel(used: number, limit: number | null): "near" | "full" | null {
  if (limit === null) return null;
  if (used >= limit) return "full";
  return used * 5 >= limit * 4 ? "near" : null;
}

/** Paket & pemakaian tenant (ADR 0020 §6-7), baca-saja. Backend otoritatif atas izin. */
export default function Plan() {
  const { t, locale, timeZone } = useI18n();
  const { api: client } = useAuth();
  const [plan, setPlan] = useState<TenantPlan | null>(null);
  const [now, setNow] = useState(0);
  const [state, setState] = useState<"loading" | "ok" | "forbidden" | "error">("loading");
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setState("loading");
    try {
      const res = await fetchTenantPlan(client);
      if (mine !== seq.current) return;
      setPlan(res);
      setNow(Date.now());
      setState("ok");
    } catch (e) {
      if (mine !== seq.current) return;
      setState(isForbidden(e) ? "forbidden" : "error");
    }
  }, [client]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const count = (n: number | null): string => (n === null ? t("plan.unlimited") : formatNumber(n, locale));

  const render = (p: TenantPlan) => {
    const planName = p.plan_code === null ? t("plan.none") : PLAN_CODES.includes(p.plan_code) ? t(`plan.name.${p.plan_code}`) : p.plan_code;
    const endsAt = p.trial_ends_at;
    const daysLeft = endsAt ? Math.max(0, Math.ceil((new Date(endsAt).getTime() - now) / DAY_MS)) : null;
    const noPlan = p.plan_code === null;
    let notice: string | null = null;
    if (noPlan) notice = t("plan.none_notice");
    else if (p.status === "trial") {
      if (daysLeft !== null) notice = t("plan.notice.trial", { days: formatNumber(daysLeft, locale, { style: "unit", unit: "day", unitDisplay: "long" }) });
    } else if (p.status !== "active") notice = t(`plan.notice.${p.status}`);

    return (
      <>
        {notice ? (
          <p role="note" className="my-3 rounded-md bg-warning-bg p-3 text-warning">
            {notice}
          </p>
        ) : null}
        <dl className="my-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          <dt className="text-muted">{t("plan.current")}</dt>
          <dd>{planName}</dd>
          <dt className="text-muted">{t("plan.status")}</dt>
          <dd>{t(`plan.status.${p.status}`)}</dd>
          {endsAt ? (
            <>
              <dt className="text-muted">{t("plan.trial_ends")}</dt>
              <dd>{formatDateTime(endsAt, timeZone, locale, { dateStyle: "long" })}</dd>
            </>
          ) : null}
        </dl>

        <h2 className="mt-4 font-semibold">{t("plan.usage.title")}</h2>
        {/* Padding sel dirapatkan di layar sempit agar 4 kolom muat di 390px. */}
        <Table className="max-md:[&_:is(th,td)]:px-2">
          <thead>
            <tr>
              <Th>{t("plan.col.resource")}</Th>
              <Th>{t("plan.col.used")}</Th>
              <Th>{t("plan.col.limit")}</Th>
              <Th>{t("plan.col.note")}</Th>
            </tr>
          </thead>
          <tbody>
            {RESOURCES.map(({ key, limit: limitKey }) => {
              const used = p.usage[key];
              const limit = p.limits[limitKey];
              // Tanpa paket, batas 0 berarti "belum ditetapkan", bukan "tercapai".
              const level = noPlan ? null : usageLevel(used, limit);
              const show = (n: number) => (key === "attachment_bytes" ? formatBytes(n, locale) : formatNumber(n, locale));
              return (
                <tr key={key}>
                  <Td>{t(`plan.resource.${key}`)}</Td>
                  <Td>{show(used)}</Td>
                  <Td>{noPlan ? "—" : limit === null ? t("plan.unlimited") : show(limit)}</Td>
                  <Td>{level ? <Badge tone={level === "full" ? "danger" : "warning"}>{t(`plan.level.${level}`)}</Badge> : null}</Td>
                </tr>
              );
            })}
          </tbody>
        </Table>

        <h2 className="mt-4 font-semibold">{t("plan.other.title")}</h2>
        <dl className="my-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          <dt className="text-muted">{t("plan.audit_retention")}</dt>
          <dd>{noPlan ? "—" : count(p.limits.audit_retention_days)}</dd>
          <dt className="text-muted">{t("plan.import_max_rows")}</dt>
          <dd>{noPlan ? "—" : count(p.limits.import_max_rows)}</dd>
        </dl>
      </>
    );
  };

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("plan.title")}</h1>
      <p className="text-muted">{t("plan.intro")}</p>
      {state === "loading" ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("plan.forbidden")}
        </p>
      ) : state === "error" ? (
        <div role="alert" className="my-2 flex items-center gap-2 text-danger">
          {t("plan.error")}
          <Button variant="secondary" onClick={() => void load()}>
            {t("plan.retry")}
          </Button>
        </div>
      ) : plan ? (
        render(plan)
      ) : null}
      {/* Tanpa izin melihat paket, unduh data tetap tersedia bagi pemegang izin ekspor. */}
      {state === "forbidden" || plan?.status === "archived" || plan?.status === "purge_pending" ? <DownloadData /> : null}
    </div>
  );
}
