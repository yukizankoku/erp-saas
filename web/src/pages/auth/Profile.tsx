import { Button } from "@erp/ui";
import { useState } from "react";
import type { ChangeEvent } from "react";

import { toProfilePhoto } from "../../account/photo";
import { UserPhoto } from "../../account/UserPhoto";
import { useAuth } from "../../auth/AuthProvider";
import type { AuthUser } from "../../auth/AuthProvider";
import { useErrorMessage } from "../../auth/errors";
import { useI18n } from "../../i18n-context";

const PHOTO = "/api/v1/auth/me/photo";

/** Profil akun sendiri: foto, nama, dan email. */
export default function Profile() {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api, user, updateUser, loadPhoto } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  if (!user) return null;

  const run = async (message: string, action: () => Promise<{ data?: AuthUser }>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const { data } = await action();
      if (data) updateUser(data);
      setNotice(message);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const choose = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // berkas yang sama bisa dipilih lagi setelah gagal
    if (!file) return;
    setNotice(null);
    let photo: Blob;
    try {
      photo = await toProfilePhoto(file);
    } catch {
      setError(t("account.photo.err.unreadable"));
      return;
    }
    await run(t("account.photo.saved"), () =>
      api.PUT(PHOTO, {
        headers: { "Content-Type": "image/jpeg" },
        body: photo as unknown as string,
        bodySerializer: (body: unknown) => body as BodyInit,
      }),
    );
  };

  return (
    <section aria-labelledby="profile-title" className="max-w-xl">
      <h1 id="profile-title" className="text-xl font-semibold">
        {t("account.profile.title")}
      </h1>
      <div className="mt-4 flex items-center gap-4">
        <UserPhoto name={user.full_name} version={user.photo_updated_at} load={loadPhoto} className="size-24 text-3xl" />
        <div className="min-w-0">
          <p className="truncate font-semibold">{user.full_name}</p>
          <p className="truncate text-muted">{user.email}</p>
        </div>
      </div>
      <fieldset className="mt-6 flex flex-col gap-2 rounded-md border border-border p-3" aria-busy={busy}>
        <legend>{t("account.photo.title")}</legend>
        <label htmlFor="profile-photo">{t("account.photo.choose")}</label>
        <input id="profile-photo" type="file" accept="image/*" disabled={busy} onChange={(e) => void choose(e)} aria-describedby="profile-photo-hint" />
        <span id="profile-photo-hint" className="text-muted">
          {t("account.photo.hint")}
        </span>
        {user.photo_updated_at ? (
          <Button type="button" variant="secondary" className="self-start" disabled={busy} onClick={() => void run(t("account.photo.removed"), () => api.DELETE(PHOTO))}>
            {t("account.photo.remove")}
          </Button>
        ) : null}
        {error ? (
          <p role="alert" className="text-danger">
            {error}
          </p>
        ) : null}
        {notice ? (
          <p role="status" className="text-success">
            {notice}
          </p>
        ) : null}
      </fieldset>
    </section>
  );
}
