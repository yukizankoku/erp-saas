import { ApiError } from "@erp/api-client";
import { Button } from "@erp/ui";
import { useEffect, useState } from "react";
import type { ChangeEvent } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { CompanyRow, LogoType, OrgApi } from "./api";

// Cermin batas backend (`app/modules/org/logo.py`); backend tetap otoritatif.
export const LOGO_MAX_BYTES = 1024 * 1024;
const LOGO_TYPES: readonly string[] = ["image/png", "image/jpeg", "image/webp"];

interface Props {
  company: CompanyRow;
  api: OrgApi;
  onChanged: (company: CompanyRow) => void;
  /** Versi company basi (409): daftar perlu dimuat ulang. */
  onStale: () => void;
}

/** Logo perusahaan: pratinjau, unggah (URL bertanda tangan → PUT → PATCH `logo_key`), hapus. */
export function CompanyLogo({ company, api, onChanged, onStale }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [preview, setPreview] = useState<{ key: string; url: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const { id, logo_key: key } = company;

  useEffect(() => {
    if (!key) return;
    let stale = false;
    api.logoUrl(id).then(
      (url) => {
        if (!stale) setPreview({ key, url });
      },
      () => {
        if (!stale) setError(t("companies.logo.err.preview"));
      },
    );
    return () => {
      stale = true;
    };
  }, [api, id, key, t]);

  const run = async (message: string, action: () => Promise<CompanyRow>) => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      onChanged(await action());
      setDone(message);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) setError(t("companies.forbidden_write"));
      else if (err instanceof ApiError) {
        setError(errorMessage(err));
        if (err.status === 409 || err.status === 412) onStale();
      } else setError(t("companies.logo.err.upload"));
    } finally {
      setBusy(false);
    }
  };

  const choose = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ""; // berkas yang sama bisa dipilih lagi setelah gagal
    if (!file) return;
    setDone(null);
    if (!LOGO_TYPES.includes(file.type)) return setError(t("companies.logo.err.type"));
    if (file.size === 0 || file.size > LOGO_MAX_BYTES) return setError(t("companies.logo.err.size"));
    void run(t("companies.logo.saved"), async () => {
      const ticket = await api.logoUploadUrl(id, file.type as LogoType, file.size);
      const put = await fetch(ticket.upload.url, { method: ticket.upload.method, headers: ticket.upload.headers, body: file });
      if (!put.ok) throw new Error("upload failed");
      return api.update(id, company.version, { logo_key: ticket.logo_key });
    });
  };

  return (
    <fieldset className="flex flex-col gap-2 rounded-md border border-border p-3" aria-busy={busy}>
      <legend>{t("companies.logo.title")}</legend>
      {key && preview?.key === key ? (
        <img src={preview.url} alt={t("companies.logo.alt", { name: company.legal_name })} className="h-24 w-24 object-contain" />
      ) : key ? null : (
        <p className="text-muted">{t("companies.logo.empty")}</p>
      )}
      <label htmlFor="co-logo-file">{t("companies.logo.choose")}</label>
      <input id="co-logo-file" type="file" accept={LOGO_TYPES.join(",")} disabled={busy} onChange={choose} aria-describedby="co-logo-hint" />
      <span id="co-logo-hint" className="text-muted">
        {t("companies.logo.hint")}
      </span>
      {key ? (
        <Button type="button" variant="secondary" className="self-start" disabled={busy} onClick={() => void run(t("companies.logo.removed"), () => api.update(id, company.version, { logo_key: null }))}>
          {t("companies.logo.remove")}
        </Button>
      ) : null}
      {error ? (
        <p role="alert" className="text-danger">
          {error}
        </p>
      ) : null}
      {done ? (
        <p role="status" className="text-success">
          {done}
        </p>
      ) : null}
    </fieldset>
  );
}
