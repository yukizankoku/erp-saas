import { formatDateTime } from "@erp/i18n";
import { Button } from "@erp/ui";

import { useI18n } from "../i18n-context";
import { Link } from "../router";
import { safeLink } from "./api";
import type { NotificationItem } from "./api";

/** Satu notifikasi. Judul/isi dirender sebagai teks (React meng-escape); tautan hanya path internal. */
export function NotificationRow({
  item,
  onRead,
  onNavigate,
}: {
  item: NotificationItem;
  onRead: (item: NotificationItem) => void;
  onNavigate?: () => void;
}) {
  const { t, locale, timeZone } = useI18n();
  const link = safeLink(item.link);
  const unread = item.read_at === null;
  const title = link ? (
    <Link
      to={link}
      className="font-medium text-primary underline"
      onClick={() => {
        if (unread) onRead(item);
        onNavigate?.();
      }}
    >
      {item.title}
    </Link>
  ) : (
    <span className="font-medium">{item.title}</span>
  );
  return (
    <li className="flex items-start gap-2 border-b border-border py-2 last:border-b-0" data-unread={unread}>
      <span aria-hidden="true" className={`mt-2 size-2 shrink-0 rounded-full ${unread ? "bg-primary" : "bg-transparent"}`} />
      <div className="min-w-0 flex-1">
        {unread ? <span className="sr-only">{t("notifications.unread")}: </span> : null}
        {title}
        {item.body ? <p className="break-words text-muted">{item.body}</p> : null}
        <p className="text-xs text-muted">{formatDateTime(item.created_at, timeZone, locale)}</p>
      </div>
      {unread ? (
        <Button variant="ghost" aria-label={t("notifications.mark_read_aria", { title: item.title })} onClick={() => onRead(item)}>
          {t("notifications.mark_read")}
        </Button>
      ) : null}
    </li>
  );
}
