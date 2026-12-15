import { useCallback, useEffect, useState } from "react";

import { emitNotificationsChanged, isUnavailable } from "./api";
import type { NotificationItem, NotificationsApi } from "./api";

/** Daftar notifikasi + aksi tandai dibaca; `error` true bila gagal (bukan 404/403). */
export function useNotificationList(api: NotificationsApi | null, limit: number, unreadOnly = false) {
  const [items, setItems] = useState<NotificationItem[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState(false);

  const load = useCallback(
    async (cursor?: string | null) => {
      if (!api) return;
      try {
        const page = await api.list({ limit, cursor, unreadOnly });
        setItems((prev) => (cursor && prev ? [...prev, ...page.items] : page.items));
        setNext(page.next_cursor);
        setError(false);
      } catch (e) {
        setError(true);
        if (isUnavailable(e)) setItems([]);
      }
    },
    [api, limit, unreadOnly],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const markRead = useCallback(
    async (item: NotificationItem) => {
      if (!api) return;
      try {
        const updated = await api.markRead(item.id);
        setItems((prev) => prev?.map((i) => (i.id === item.id ? { ...i, read_at: updated.read_at ?? new Date().toISOString() } : i)) ?? prev);
        emitNotificationsChanged();
      } catch {
        setError(true);
      }
    },
    [api],
  );

  const markAllRead = useCallback(async () => {
    if (!api) return;
    try {
      await api.markAllRead();
      const now = new Date().toISOString();
      setItems((prev) => prev?.map((i) => (i.read_at ? i : { ...i, read_at: now })) ?? prev);
      emitNotificationsChanged();
    } catch {
      setError(true);
    }
  }, [api]);

  return { items, next, error, loadMore: () => load(next), markRead, markAllRead };
}
