import type { components } from "@erp/api-client";
import { formatDateTime } from "@erp/i18n";
import { Badge, Button, Dialog, DialogContent, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useRef, useState } from "react";

import { useAuth } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { FormError } from "../../auth/Field";
import { useI18n } from "../../i18n-context";

type Session = components["schemas"]["SessionOut"];

export default function Sessions() {
  const { t, locale, timeZone: tz } = useI18n();
  const errorMessage = useErrorMessage();
  const { api, logout } = useAuth();
  const [sessions, setSessions] = useState<Session[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<Session | "others" | null>(null);
  const busy = useRef(false); // cegah pencabutan ganda bila konfirmasi diklik dua kali

  // `quiet`: muat ulang setelah pencabutan berhasil. Daftar sudah diperbarui lokal, jadi kegagalan
  // tidak ditampilkan bersama notice sukses dan daftar lama (#189).
  const load = useCallback(async (quiet = false) => {
    try {
      const { data } = await api.GET("/api/v1/auth/sessions");
      setSessions(data ?? []);
    } catch (err) {
      if (!quiet) setError(errorMessage(err));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function revokeOthers() {
    if (busy.current) return;
    busy.current = true;
    setConfirming(null);
    setError(null);
    setNotice(null);
    try {
      const { data } = await api.POST("/api/v1/auth/sessions/revoke-others");
      const count = data?.revoked ?? 0;
      setSessions((prev) => prev?.filter((s) => s.current) ?? prev);
      setNotice(count > 0 ? t("auth.sessions.revoked_others", { count }) : t("auth.sessions.revoked_others_none"));
      await load(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      busy.current = false;
    }
  }

  async function revoke(s: Session) {
    if (busy.current) return;
    busy.current = true;
    setConfirming(null);
    setError(null);
    setNotice(null);
    try {
      if (s.current) return await logout(); // mencabut sesi sendiri = keluar
      await api.DELETE("/api/v1/auth/sessions/{session_id}", { params: { path: { session_id: s.id } } });
      setSessions((prev) => prev?.filter((x) => x.id !== s.id) ?? prev);
      setNotice(t("auth.sessions.revoked"));
      await load(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      busy.current = false;
    }
  }

  let dialogTitle = "";
  let dialogBody = "";
  if (confirming === "others") {
    dialogTitle = t("auth.sessions.confirm_others_title");
    dialogBody = t("auth.sessions.confirm_others_body");
  } else if (confirming) {
    const device = confirming.user_agent || t("auth.sessions.unknown_device");
    dialogTitle = t(confirming.current ? "auth.sessions.confirm_logout_title" : "auth.sessions.confirm_title");
    dialogBody = t(confirming.current ? "auth.sessions.confirm_logout_body" : "auth.sessions.confirm_body", { device });
  }

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("auth.sessions.title")}</h1>
      <p className="mt-1 mb-4 text-muted">{t("auth.sessions.intro")}</p>
      <FormError message={error} />
      <p role="status" className="mb-2 text-success">{notice}</p>
      {sessions?.some((s) => !s.current) ? (
        <div className="mb-2 flex justify-end">
          <Button variant="danger" onClick={() => setConfirming("others")}>{t("auth.sessions.revoke_others")}</Button>
        </div>
      ) : null}
      {sessions === null ? (
        <p role="status" className="text-muted">{t("page.loading")}</p>
      ) : sessions.length === 0 ? (
        <p className="text-muted">{t("auth.sessions.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("auth.sessions.device")}</Th>
              <Th>{t("auth.sessions.ip")}</Th>
              <Th>{t("auth.sessions.created")}</Th>
              <Th>{t("auth.sessions.last_used")}</Th>
              <Th>{t("auth.sessions.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {sessions.map((s) => {
              const device = s.user_agent || t("auth.sessions.unknown_device");
              return (
                <tr key={s.id}>
                  <Td>
                    <span className="break-all">{device}</span>{" "}
                    {s.current ? <Badge tone="info">{t("auth.sessions.current")}</Badge> : null}
                  </Td>
                  <Td>{s.ip_address ?? "-"}</Td>
                  <Td>{formatDateTime(s.created_at, tz, locale)}</Td>
                  <Td>{formatDateTime(s.last_used_at, tz, locale)}</Td>
                  <Td>
                    <Button
                      variant={s.current ? "secondary" : "danger"}
                      aria-label={s.current ? undefined : t("auth.sessions.revoke_aria", { device })}
                      onClick={() => setConfirming(s)}
                    >
                      {t(s.current ? "auth.sessions.logout_current" : "auth.sessions.revoke")}
                    </Button>
                  </Td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      )}
      <Dialog open={confirming !== null} onOpenChange={(o) => { if (!o) setConfirming(null); }}>
        <DialogContent title={dialogTitle} description={dialogBody}>
          <div className="flex justify-end gap-2 p-4">
            <Button variant="secondary" onClick={() => setConfirming(null)}>{t("auth.sessions.confirm_cancel")}</Button>
            <Button
              variant="danger"
              onClick={() => {
                if (confirming === "others") void revokeOthers();
                else if (confirming) void revoke(confirming);
              }}
            >
              {t("auth.sessions.confirm_ok")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
