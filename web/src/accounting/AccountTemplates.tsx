import { Button, Select } from "@erp/ui";
import { useEffect, useId, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { PageIntroProps } from "../records/pageIntro";

const TEMPLATES = ["trade", "service", "manufacturing"] as const;

/** Perusahaan tanpa akun: pasang bagan akun siap pakai sekali klik (ACC-01). Hilang begitu ada akun. */
export default function AccountTemplates({ companyId, canCreate, reloadKey, onChanged }: PageIntroProps) {
  const { t } = useI18n();
  const { api } = useAuth();
  const errorMessage = useErrorMessage();
  const id = useId();
  const [empty, setEmpty] = useState(false);
  const [template, setTemplate] = useState<(typeof TEMPLATES)[number]>("trade");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [created, setCreated] = useState<number | null>(null);

  useEffect(() => {
    if (!canCreate) return;
    let live = true;
    const query = { company_id: companyId, page_size: 1 };
    api.GET("/api/v1/accounting/accounts", { params: { query } }).then(
      ({ data }) => live && setEmpty(data?.items.length === 0),
      () => live && setEmpty(false), // daftar di bawahnya sudah menampilkan galatnya
    );
    return () => {
      live = false;
    };
  }, [api, companyId, canCreate, reloadKey]);

  const install = async () => {
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.POST("/api/v1/accounting/account-templates", { body: { company_id: companyId, template } });
      setCreated(data?.created ?? 0);
      setEmpty(false);
      onChanged();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  if (created !== null) return <p role="status" className="my-3 text-success">{t("accounting.templates.done", { count: created })}</p>;
  if (!empty || !canCreate) return null;
  return (
    <section aria-labelledby={`${id}-title`} className="my-3 flex max-w-2xl flex-col gap-3 rounded-md border border-border p-4">
      <div>
        <h2 id={`${id}-title`} className="font-semibold">{t("accounting.templates.title")}</h2>
        <p className="text-muted">{t("accounting.templates.body")}</p>
      </div>
      {error ? <p role="alert" className="text-danger">{errorMessage(error)}</p> : null}
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1">
          {t("accounting.templates.kind")}
          <Select value={template} disabled={busy} onChange={(e) => setTemplate(e.target.value as typeof template)}>
            {TEMPLATES.map((key) => (
              <option key={key} value={key}>{t(`accounting.templates.${key}`)}</option>
            ))}
          </Select>
        </label>
        <Button disabled={busy} onClick={() => void install()}>{t("accounting.templates.install")}</Button>
      </div>
    </section>
  );
}
