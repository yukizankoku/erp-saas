import { Badge } from "@erp/ui";

import { APP_NAME } from "../config";
import { useI18n } from "../i18n-context";

export default function Home() {
  const { t } = useI18n();
  return (
    <div>
      <h1 className="text-xl font-semibold">{t("app.welcome", { name: APP_NAME })}</h1>
      <p className="mt-2 text-muted">{t("app.skeleton")}</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <Badge tone="info">{t("status.draft")}</Badge>
        <Badge tone="success">{t("status.approved")}</Badge>
      </div>
    </div>
  );
}
