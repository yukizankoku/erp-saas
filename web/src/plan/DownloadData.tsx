import { Button } from "@erp/ui";
import { useCallback, useEffect, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { ExportFormat } from "../records/datasource";
import { download } from "../records/download";
import { fetchExportFile, fetchExportSources } from "./api";
import type { ExportSources } from "./api";

const FORMATS: ExportFormat[] = ["xlsx", "csv"];

/**
 * "Unduh data" untuk tenant arsip (ADR 0020 §6): layar daftar dan metadata ditolak, jadi berkas diminta langsung
 * dari rute ekspor. Tidak menampilkan apa pun selama tenant tidak diarsipkan.
 */
export function DownloadData() {
  const { t } = useI18n();
  const message = useErrorMessage();
  const { api: client } = useAuth();
  const [sources, setSources] = useState<ExportSources | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setFailed(false);
    try {
      const res = await fetchExportSources(client);
      if (mine === seq.current) setSources(res);
    } catch (e) {
      // Tanpa izin: tak ada yang ditawarkan. Penolakan paket (`plan.read_only`, bukan larangan izin)
      // berarti rute ini kehilangan pengecualian arsipnya: tampilkan galat, jangan diam (review #449).
      if (mine === seq.current) setFailed(!isForbidden(e));
    }
  }, [client]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // Satu unduhan pada satu waktu: server menolak ekspor paralel dari akun yang sama.
  const start = async (base: string, format: ExportFormat) => {
    setBusy(true);
    setError(null);
    try {
      download(await fetchExportFile(client, base, format));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  if (failed) {
    return (
      <div role="alert" className="mt-4 flex items-center gap-2 text-danger">
        {t("plan.download.error")}
        <Button variant="secondary" onClick={() => void load()}>
          {t("plan.retry")}
        </Button>
      </div>
    );
  }
  if (!sources?.archived) return null;

  return (
    <section aria-labelledby="download-data" className="mt-4">
      <h2 id="download-data" className="font-semibold">
        {t("plan.download.title")}
      </h2>
      {sources.items.length === 0 ? (
        <p className="text-muted">{t("plan.download.empty")}</p>
      ) : (
        <>
          <p className="text-muted">{t("plan.download.intro")}</p>
          <ul className="my-2 space-y-2">
            {sources.items.map(({ key, base }) => {
              const name = t(`model.${key}.plural`);
              return (
                <li key={key} className="flex flex-wrap items-center gap-2">
                  <span className="min-w-40 flex-1">{name}</span>
                  {FORMATS.map((format) => (
                    <Button
                      key={format}
                      variant="secondary"
                      disabled={busy}
                      aria-label={t("plan.download.action", { name, format: format.toUpperCase() })}
                      onClick={() => void start(base, format)}
                    >
                      {format.toUpperCase()}
                    </Button>
                  ))}
                </li>
              );
            })}
          </ul>
          {busy ? <p role="status">{t("records.export.busy")}</p> : null}
          {error ? (
            <p role="alert" className="text-danger">
              {error}
            </p>
          ) : null}
        </>
      )}
    </section>
  );
}
