import { Button } from "@erp/ui";

import { useI18n } from "../i18n-context";
import { Link } from "../router";
import { Icon } from "../shell/icons";
import { Popover } from "../shell/Popover";
import { NotificationRow } from "./NotificationRow";
import { useNotificationList } from "./useNotificationList";
import { useNotificationsApi, useUnreadCount } from "./useUnreadCount";

const DROPDOWN_LIMIT = 8;

function BellPanel({ close }: { close: () => void }) {
  const { t } = useI18n();
  const api = useNotificationsApi();
  const { items, error, markRead, markAllRead } = useNotificationList(api, DROPDOWN_LIMIT);
  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="font-semibold">{t("shell.notifications")}</span>
        <Button variant="ghost" onClick={() => void markAllRead()}>{t("notifications.mark_all_read")}</Button>
      </div>
      {error ? <p role="alert" className="text-danger">{t("notifications.error")}</p> : null}
      {items === null ? (
        <p role="status" className="text-muted">{t("page.loading")}</p>
      ) : items.length === 0 ? (
        <p className="text-muted">{t("shell.notifications.empty")}</p>
      ) : (
        <ul className="max-h-96 overflow-y-auto">
          {items.map((i) => (
            <NotificationRow key={i.id} item={i} onRead={(x) => void markRead(x)} onNavigate={close} />
          ))}
        </ul>
      )}
      <div className="mt-2 flex justify-between gap-3 border-t border-border pt-2">
        <Link to="/notifications" className="text-primary underline" onClick={close}>{t("notifications.view_all")}</Link>
        <Link to="/notifications/preferences" className="text-primary underline" onClick={close}>{t("notifications.preferences")}</Link>
      </div>
    </div>
  );
}

/** Lonceng top bar. Tersembunyi bila belum login atau endpoint 404/403 (polling berhenti). */
export function NotificationBell() {
  const { t } = useI18n();
  const { count, available } = useUnreadCount();
  if (!available) return null;
  const label = count > 0 ? t("notifications.bell_aria_unread", { count }) : t("shell.notifications");
  return (
    <>
      <Popover
        label={label}
        panelClassName="w-96"
        trigger={
          <span className="relative grid place-items-center">
            <Icon name="bell" />
            {count > 0 ? (
              <span aria-hidden="true" className="absolute -right-2 -top-2 min-w-4 rounded-full bg-danger px-1 text-center text-[10px] font-semibold leading-4 text-white">
                {count > 99 ? "99+" : count}
              </span>
            ) : null}
          </span>
        }
      >
        {(close) => <BellPanel close={close} />}
      </Popover>
      <span role="status" className="sr-only">{count > 0 ? t("notifications.unread_count", { count }) : ""}</span>
    </>
  );
}
