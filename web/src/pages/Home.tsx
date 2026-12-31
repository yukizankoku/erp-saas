import { Badge } from "@erp/ui";
import { useMemo } from "react";

import { useCompany } from "../company/CompanyContext";
import { APP_NAME } from "../config";
import { useI18n } from "../i18n-context";
import { Link } from "../router";
import { flattenLeaves } from "../shell/menu";
import { useMenu } from "../shell/MenuContext";

/** Langkah awal tenant baru (#26). Langkah hanya tampil bila halamannya ada di menu pengguna. */
const STEPS = [
  { key: "company", route: "/org/companies" },
  { key: "branch", route: "/org/branches" },
  { key: "member", route: "/iam/members" },
  { key: "modules", route: "/settings/modules" },
] as const;

function FirstSteps() {
  const { t } = useI18n();
  const { menu } = useMenu();
  const { companies, status } = useCompany();
  const routes = useMemo(() => new Set(flattenLeaves(menu).map((l) => l.node.route)), [menu]);
  const steps = STEPS.filter((s) => routes.has(s.route));
  if (!steps.length) return null;
  // Hanya langkah perusahaan yang bisa diperiksa dari data yang sudah dimuat shell.
  const noCompany = status === "ready" && companies.length === 0;
  const done = (key: string) => key === "company" && status === "ready" && companies.length > 0;
  return (
    <section aria-labelledby="first-steps" className="mt-6 max-w-2xl">
      <h2 id="first-steps" className="text-lg font-semibold">{t("home.start.title")}</h2>
      <p className="text-muted">{t(noCompany ? "home.start.intro_empty" : "home.start.intro")}</p>
      <ol className="mt-3 space-y-3">
        {steps.map((s, i) => (
          <li key={s.key} className="rounded-md border border-border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-muted">{i + 1}.</span>
              <Link to={s.route} className="font-medium text-primary hover:underline">
                {t(`home.start.${s.key}`)}
              </Link>
              {done(s.key) && <Badge tone="success">{t("home.start.done")}</Badge>}
              {noCompany && s.key === "company" && <Badge tone="info">{t("home.start.here")}</Badge>}
            </div>
            <p className="mt-1 text-sm text-muted">{t(`home.start.${s.key}_hint`)}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}

export default function Home() {
  const { t } = useI18n();
  return (
    <div>
      <h1 className="text-xl font-semibold">{t("app.welcome", { name: APP_NAME })}</h1>
      <FirstSteps />
    </div>
  );
}
