import { Button, Select } from "@erp/ui";
import { useEffect, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { FormError } from "../auth/Field";
import { useI18n } from "../i18n-context";
import { Link } from "../router";
import type { PreferenceItem, QuietHours } from "../notifications/api";
import { useNotificationsApi } from "../notifications/useUnreadCount";

const ZONES = ["Asia/Jakarta", "Asia/Makassar", "Asia/Jayapura", "UTC"];
const hhmm = (v: string | null): string => (v ? v.slice(0, 5) : "");

export default function NotificationPreferences() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { user } = useAuth();
  const api = useNotificationsApi();
  const [prefs, setPrefs] = useState<PreferenceItem[] | null>(null);
  const [emailVerified, setEmailVerified] = useState(true);
  const [quiet, setQuiet] = useState<{ start: string; end: string; timezone: string }>({ start: "", end: "", timezone: "Asia/Jakarta" });
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!api) return;
    let alive = true;
    void Promise.all([api.getPreferences(), api.getQuietHours()])
      .then(([p, q]) => {
        if (!alive) return;
        setPrefs(p.items);
        setEmailVerified(p.email_verified);
        setQuiet({ start: hhmm(q.start), end: hhmm(q.end), timezone: q.timezone });
      })
      .catch((e) => {
        if (!alive) return;
        setPrefs([]);
        setError(errorMessage(e));
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  const toggle = (type: string, field: "in_app" | "email", value: boolean) =>
    setPrefs((prev) => prev?.map((p) => (p.event_type === type ? { ...p, [field]: value } : p)) ?? prev);

  async function save() {
    if (!api || !prefs || saving) return;
    setError(null);
    setNotice(null);
    if ((quiet.start === "") !== (quiet.end === "")) {
      setError(t("notifications.quiet.both"));
      return;
    }
    setSaving(true);
    try {
      const q: QuietHours = { start: quiet.start || null, end: quiet.end || null, timezone: quiet.timezone };
      const [saved] = await Promise.all([
        api.putPreferences(prefs.map(({ event_type, in_app, email }) => ({ event_type, in_app, email }))),
        api.putQuietHours(q),
      ]);
      if (saved.length) setPrefs(saved);
      setNotice(t("notifications.saved"));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  const zones = [...new Set([...ZONES, quiet.timezone])];
  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">{t("notifications.preferences")}</h1>
        <Link to="/notifications" className="text-primary underline">{t("notifications.title")}</Link>
      </div>
      <p className="mt-1 mb-4 text-muted">{t("notifications.preferences.intro")}</p>
      {emailVerified ? null : <p role="note" className="mb-4 break-words rounded-md bg-warning-bg p-3 text-warning">{t("notifications.email_unverified", { email: user?.email ?? "" })}</p>}
      <FormError message={error} />
      <p role="status" className="mb-2 text-success">{notice}</p>
      {prefs === null ? (
        <p role="status" className="text-muted">{t("page.loading")}</p>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
          className="space-y-6"
        >
          <fieldset>
            <legend className="mb-2 font-semibold">{t("notifications.channels")}</legend>
            {prefs.length === 0 ? (
              <p className="text-muted">{t("notifications.preferences.empty")}</p>
            ) : (
              <ul className="rounded-lg border border-border bg-surface px-3">
                {prefs.map((p) => (
                  <li key={p.event_type} className="flex flex-wrap items-center justify-between gap-3 border-b border-border py-2 last:border-b-0">
                    <span className="min-w-0 break-words">{p.title}</span>
                    <span className="flex gap-4">
                      <label className="flex items-center gap-2">
                        <input type="checkbox" className="size-5" checked={p.in_app} aria-label={`${p.title}: ${t("notifications.channel.in_app")}`} onChange={(e) => toggle(p.event_type, "in_app", e.target.checked)} />
                        {t("notifications.channel.in_app")}
                      </label>
                      <label className="flex items-center gap-2">
                        <input type="checkbox" className="size-5" checked={p.email} aria-label={`${p.title}: ${t("notifications.channel.email")}`} onChange={(e) => toggle(p.event_type, "email", e.target.checked)} />
                        {t("notifications.channel.email")}
                      </label>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </fieldset>
          <fieldset>
            <legend className="mb-1 font-semibold">{t("notifications.quiet.title")}</legend>
            <p className="mb-2 text-muted">{t("notifications.quiet.hint")}</p>
            <div className="flex flex-wrap items-end gap-3">
              <label className="flex flex-col gap-1">
                {t("notifications.quiet.start")}
                <input type="time" value={quiet.start} onChange={(e) => setQuiet({ ...quiet, start: e.target.value })} className="h-ctl rounded-md border border-border bg-surface px-2" />
              </label>
              <label className="flex flex-col gap-1">
                {t("notifications.quiet.end")}
                <input type="time" value={quiet.end} onChange={(e) => setQuiet({ ...quiet, end: e.target.value })} className="h-ctl rounded-md border border-border bg-surface px-2" />
              </label>
              <label className="flex flex-col gap-1">
                {t("shell.timezone")}
                <Select value={quiet.timezone} onChange={(e) => setQuiet({ ...quiet, timezone: e.target.value })} className="w-44">
                  {zones.map((z) => (
                    <option key={z} value={z}>{z}</option>
                  ))}
                </Select>
              </label>
              <Button type="button" variant="ghost" onClick={() => setQuiet({ ...quiet, start: "", end: "" })}>{t("notifications.quiet.clear")}</Button>
            </div>
          </fieldset>
          <Button type="submit" disabled={saving}>{t("notifications.save")}</Button>
        </form>
      )}
    </div>
  );
}
