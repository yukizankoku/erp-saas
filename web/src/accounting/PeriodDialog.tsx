import { ApiError } from "@erp/api-client";
import { Button, Dialog, DialogContent } from "@erp/ui";
import { useId, useRef, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";

interface Props {
  action: "close" | "reopen";
  /** Nama bulan, mis. "November 2026". */
  month: string;
  onConfirm: (reason: string) => Promise<void>;
  onClose: () => void;
}

/** Konfirmasi tutup atau buka kembali periode; membuka kembali wajib memberi alasan. */
export function PeriodDialog({ action, month, onConfirm, onClose }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const id = useId();
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const guard = useRef(false);

  const submit = async () => {
    if (guard.current) return;
    const text = reason.trim();
    setMissing(action === "reopen" && !text);
    if (action === "reopen" && !text) return;
    guard.current = true;
    setBusy(true);
    setError(null);
    try {
      await onConfirm(text);
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      guard.current = false;
      setBusy(false);
    }
  };

  const message = error instanceof ApiError && error.fieldErrors[0]?.msg ? error.fieldErrors[0].msg : error ? errorMessage(error) : null;
  return (
    <Dialog open onOpenChange={(o) => (o || busy ? undefined : onClose())}>
      <DialogContent title={t(`periods.${action}.title`, { month })} description={t(`periods.${action}.body`, { month })}>
        <div className="flex flex-col gap-1 p-4">
          {action === "reopen" && (
            <>
              <label htmlFor={`${id}-reason`}>{t("periods.reason")}</label>
              <textarea
                id={`${id}-reason`}
                rows={3}
                maxLength={500}
                className="w-full rounded-md border border-border bg-surface p-2 text-fg aria-[invalid=true]:border-danger"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                aria-required
                aria-invalid={missing || undefined}
                aria-describedby={missing ? `${id}-missing` : undefined}
              />
              {missing && <span id={`${id}-missing`} className="text-danger">{t("periods.reason_required")}</span>}
            </>
          )}
          {message && <p role="alert" className="text-danger">{message}</p>}
        </div>
        <div className="flex flex-wrap justify-end gap-2 border-t border-border p-4">
          <Button disabled={busy} onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant={action === "close" ? "primary" : "danger"} disabled={busy} onClick={() => void submit()}>
            {t(`periods.${action}`)}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
