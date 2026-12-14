import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { createNotificationsApi, isUnavailable, NOTIFICATIONS_CHANGED } from "./api";
import type { NotificationsApi } from "./api";

export const POLL_INTERVAL_MS = 60_000;

/** Api notifikasi untuk user yang sedang masuk; null bila belum login / tanpa provider. */
export function useNotificationsApi(): NotificationsApi | null {
  const auth = useOptionalAuth();
  const client = auth?.status === "authenticated" ? auth.api : null;
  return useMemo(() => (client ? createNotificationsApi(client) : null), [client]);
}

/**
 * Jumlah belum dibaca dengan polling: jeda saat tab tersembunyi (+ segarkan saat kembali terlihat),
 * tak ada request tumpang tindih, dan berhenti permanen setelah 404/403 (`available=false`).
 * Error lain (jaringan/5xx) diabaikan senyap dan dicoba lagi pada tick berikutnya.
 */
export function useUnreadCount(intervalMs = POLL_INTERVAL_MS) {
  const api = useNotificationsApi();
  const [count, setCount] = useState(0);
  const [available, setAvailable] = useState(true);
  const stopped = useRef(false);
  const inflight = useRef(false);

  const refresh = useCallback(async () => {
    if (!api || stopped.current || inflight.current) return;
    inflight.current = true;
    try {
      setCount(await api.unreadCount());
    } catch (e) {
      if (isUnavailable(e)) {
        stopped.current = true;
        setAvailable(false);
      }
    } finally {
      inflight.current = false;
    }
  }, [api]);

  useEffect(() => {
    if (!api) return;
    stopped.current = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setAvailable(true);
    let timer: ReturnType<typeof setInterval> | null = null;
    const stop = () => {
      if (timer !== null) clearInterval(timer);
      timer = null;
    };
    const start = () => {
      stop();
      if (stopped.current) return;
      void refresh();
      timer = setInterval(() => {
        if (stopped.current) return stop();
        void refresh();
      }, intervalMs);
    };
    const onVisibility = () => (document.hidden ? stop() : start());
    const onChanged = () => void refresh();
    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener(NOTIFICATIONS_CHANGED, onChanged);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener(NOTIFICATIONS_CHANGED, onChanged);
    };
  }, [api, refresh, intervalMs]);

  return { count, available: available && api !== null, refresh, setCount };
}
