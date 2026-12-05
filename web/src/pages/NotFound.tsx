import { useI18n } from "../i18n-context";
import { Link } from "../router";

export default function NotFound() {
  const { t } = useI18n();
  return (
    <div>
      <h1 className="text-xl font-semibold">{t("page.notfound")}</h1>
      <p className="mt-2 text-muted">{t("page.notfound.help")}</p>
      <Link to="/" className="mt-3 inline-block text-primary underline">{t("menu.home")}</Link>
    </div>
  );
}
