import { Button } from "@erp/ui";
import { useRef, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { ExportFile, ExportFormat } from "./datasource";
import { download } from "./download";

const FORMATS: ExportFormat[] = ["xlsx", "csv"];

interface Props {
  run: (format: ExportFormat) => Promise<ExportFile>;
  /** Label kolom yang tampil tetapi tidak masuk berkas. */
  omitted: string[];
}

/** Ekspor tampilan daftar saat ini; baris & kolom ditentukan `run`. */
export function ExportMenu({ run, omitted }: Props) {
  const { t } = useI18n();
  const message = useErrorMessage();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const menu = useRef<HTMLDetailsElement>(null);
  const start = async (format: ExportFormat) => {
    setBusy(true);
    setError(null);
    try {
      download(await run(format));
      if (menu.current) menu.current.open = false;
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <details ref={menu} className="relative">
      <summary className="inline-flex h-ctl cursor-pointer items-center rounded-md border border-border bg-surface px-3">
        {t("records.export")}
      </summary>
      <div className="absolute right-0 z-20 mt-1 w-64 space-y-2 rounded-md border border-border bg-surface p-3 shadow-md">
        <p className="text-muted">{t("records.export.hint")}</p>
        {omitted.length > 0 && <p className="text-muted">{t("records.export.omitted", { fields: omitted.join(", ") })}</p>}
        {FORMATS.map((f) => (
          <Button key={f} variant="ghost" disabled={busy} onClick={() => void start(f)}>{t(`records.export.${f}`)}</Button>
        ))}
        {busy && <p role="status">{t("records.export.busy")}</p>}
        {error && <p role="alert" className="text-danger">{error}</p>}
      </div>
    </details>
  );
}
