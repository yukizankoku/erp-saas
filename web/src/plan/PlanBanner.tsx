import { formatNumber } from "@erp/i18n";
import { useEffect, useState } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { Link, useRouter } from "../router";
import type { MenuNode } from "../shell/menu";
import { fetchTenantPlan } from "./api";
import type { TenantPlan } from "./api";
import { clearPlanSignal, usePlanSignal } from "./planSignal";

const PLAN_ROUTE = "/settings/plan";
const TRIAL_WARN_DAYS = 7;
const DAY_MS = 86_400_000;

export const daysLeft = (endsAt: string, now: number): number => Math.max(0, Math.ceil((new Date(endsAt).getTime() - now) / DAY_MS));

const hasRoute = (nodes: MenuNode[], route: string): boolean => nodes.some((n) => n.route === route || hasRoute(n.children, route));

/**
 * Banner trial hampir habis & mode baca-saja (ADR 0020 §6–7). Paket hanya diminta bila menu server memuat halaman paket
 * (pemegang `core.plan.view`); pengguna lain cukup dari penolakan `plan.read_only`, tanpa angka maupun tautan. Pada tenant
 * yang diarsipkan menu ikut ditolak, jadi izin dicoba lewat endpoint paket (satu-satunya rute yang masih terbuka).
 */
export function PlanBanner({ menu, menuReady }: { menu: MenuNode[]; menuReady: boolean }) {
  const { t, locale } = useI18n();
  const { path } = useRouter();
  const auth = useOptionalAuth();
  const client = auth?.status === "authenticated" ? auth.api : null;
  const userId = auth?.user?.id ?? null;
  const signal = usePlanSignal(auth?.activeTenantId ?? null);
  const [loaded, setLoaded] = useState<{ plan: TenantPlan; now: number; userId: string | null } | null>(null);
  // Halaman paket sudah menampilkan pemberitahuannya sendiri.
  const onPlanPage = path === PLAN_ROUTE;
  const wanted = !onPlanPage && ((menuReady && hasRoute(menu, PLAN_ROUTE)) || Boolean(signal?.blocked));

  useEffect(() => {
    if (!client || !wanted) return;
    let alive = true;
    fetchTenantPlan(client).then(
      (plan) => {
        if (!alive) return;
        setLoaded({ plan, now: Date.now(), userId });
        // Paket sudah dipulihkan sejak penolakan terakhir.
        if (plan.status === "active" || plan.status === "trial") clearPlanSignal();
      },
      () => {
        if (alive) setLoaded(null);
      },
    );
    return () => {
      alive = false;
    };
  }, [client, wanted, signal, userId]);

  if (!client || onPlanPage) return null;

  // Hasil milik user lain, atau yang izinnya sudah tidak ada, tidak ditampilkan.
  const plan = wanted && loaded?.userId === userId ? loaded.plan : undefined;
  let text: string | null = null;
  if (plan && plan.status !== "active" && plan.status !== "trial") text = t(`plan.notice.${plan.status}`);
  else if (signal) text = t(signal.blocked ? "plan.notice.blocked" : "plan.notice.read_only");
  else if (plan?.status === "trial" && plan.trial_ends_at) {
    const days = daysLeft(plan.trial_ends_at, loaded!.now);
    if (days <= TRIAL_WARN_DAYS) text = t("plan.notice.trial", { days: formatNumber(days, locale, { style: "unit", unit: "day", unitDisplay: "long" }) });
  }

  return (
    // Wadah live region selalu ada agar perubahan isinya dibacakan.
    <div role="status" data-testid="plan-banner">
      {text ? (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-md bg-warning-bg p-3 text-warning">
          <span>{text}</span>
          {plan ? (
            <Link to={PLAN_ROUTE} className="underline">
              {t("plan.banner.link")}
            </Link>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
