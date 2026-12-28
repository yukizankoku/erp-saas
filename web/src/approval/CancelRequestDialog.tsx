import { ApiError } from "@erp/api-client";
import { Button, Dialog, DialogContent } from "@erp/ui";
import { useRef, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { isReasonValid } from "./api";

interface Props {
  document: string;
  /** Pengelola alur wajib memberi alasan; bagi pengaju opsional. */
  reasonRequired: boolean;
  onCancelRequest: (reason: string | null) => Promise<void>;
  onClose: () => void;
}

/** Konfirmasi pembatalan pengajuan (#16). 409 ditangani halaman (data dimuat ulang). */
export function CancelRequestDialog({ document, reasonRequired, onCancelRequest, onClose }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [reason, setReason] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const guard = useRef(false);

  const submit = async () => {
    if (guard.current) return;
    const text = reason.trim();
    setFormError(null);
    if (reasonRequired && !isReasonValid(text)) {
      setFieldError(t("approvals.err.reason_required"));
      return;
    }
    setFieldError(null);
    guard.current = true;
    setBusy(true);
    try {
      await onCancelRequest(text || null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 422) setFieldError(t("approvals.err.invalid_note"));
      else setFormError(errorMessage(e));
    } finally {
      guard.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(o) => (o || busy ? undefined : onClose())}>
      <DialogContent title={t("approvals.cancel.title")} description={t("approvals.cancel.body", { document })}>
        <div className="flex flex-col gap-1 p-4">
          <label htmlFor="appr-cancel-reason">{t(reasonRequired ? "approvals.cancel.reason" : "approvals.cancel.reason_optional")}</label>
          <textarea
            id="appr-cancel-reason"
            rows={3}
            maxLength={2000}
            className="w-full rounded-md border border-border bg-surface p-2 text-fg aria-[invalid=true]:border-danger"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            aria-required={reasonRequired}
            aria-invalid={fieldError ? true : undefined}
            aria-describedby={fieldError ? "appr-cancel-err" : reasonRequired ? "appr-cancel-hint" : undefined}
          />
          {reasonRequired ? (
            <span id="appr-cancel-hint" className="text-muted">
              {t("approvals.cancel.reason_hint")}
            </span>
          ) : null}
          {fieldError ? (
            <span id="appr-cancel-err" className="text-danger">
              {fieldError}
            </span>
          ) : null}
          {formError ? (
            <p role="alert" className="text-danger">
              {formError}
            </p>
          ) : null}
        </div>
        <div className="flex flex-wrap justify-end gap-2 border-t border-border p-4">
          <Button disabled={busy} onClick={onClose}>
            {t("approvals.cancel.keep")}
          </Button>
          <Button variant="danger" disabled={busy} onClick={() => void submit()}>
            {t("approvals.btn.cancel")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
