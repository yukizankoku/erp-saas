import { Button } from "@erp/ui";
import { useState } from "react";

import { useI18n } from "../i18n-context";
import { Link } from "../router";
import { NotificationRow } from "../notifications/NotificationRow";
import { useNotificationList } from "../notifications/useNotificationList";
import { useNotificationsApi } from "../notifications/useUnreadCount";

const PAGE_SIZE = 30;

export default function Notifications() {
  const { t } = useI18n();
  const api = useNotificationsApi();
  const [unreadOnly, setUnreadOnly] = useState(false);
  const { items, next, error, loadMore, markRead, markAllRead } = useNotificationList(api, PAGE_SIZE, unreadOnly);
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">{t("notifications.title")}</h1>
        <Link to="/notifications/preferences" className="text-primary underline">{t("notifications.preferences")}</Link>
      </div>
      <div className="my-3 flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2">
          <input type="checkbox" className="size-5" checked={unreadOnly} onChange={(e) => setUnreadOnly(e.target.checked)} />
          {t("notifications.unread_only")}
        </label>
        <Button variant="secondary" onClick={() => void markAllRead()}>{t("notifications.mark_all_read")}</Button>
      </div>
      {error ? <p role="alert" className="text-danger">{t("notifications.error")}</p> : null}
      {items === null ? (
        <p role="status" className="text-muted">{t("page.loading")}</p>
      ) : items.length === 0 ? (
        <p className="text-muted">{t("shell.notifications.empty")}</p>
      ) : (
        <ul className="rounded-lg border border-border bg-surface px-3">
          {items.map((i) => (
            <NotificationRow key={i.id} item={i} onRead={(x) => void markRead(x)} />
          ))}
        </ul>
      )}
      {next ? (
        <Button className="mt-3" variant="secondary" onClick={() => void loadMore()}>{t("notifications.load_more")}</Button>
      ) : null}
    </div>
  );
}
