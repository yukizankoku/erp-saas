import { ApiError } from "@erp/api-client";
import { Button, Dialog, DialogClose, DialogContent } from "@erp/ui";
import { useEffect, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";

interface Props {
  /** Label record yang akan dihapus (mis. kode); `null` = dialog tertutup. */
  label: string | null;
  onConfirm: () => Promise<void>;
  onClose: () => void;
  /** Versi basi (diubah orang lain): pemanggil memuat ulang daftar; dialog tetap terbuka dengan pesannya. */
  onStale?: () => void;
}

/** Konfirmasi hapus (soft delete) record org; record bisa dipulihkan dari Recycle Bin. */
export function DeleteDialog({ label, onConfirm, onClose, onStale }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setError(null);
  }, [label]);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      onClose();
    } catch (e) {
      setError(errorMessage(e)); // mis. 409 `org.in_use`, konflik versi, 403
      if (e instanceof ApiError && e.code === "record.version_conflict") onStale?.();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={label !== null} onOpenChange={(o) => (o || busy ? undefined : onClose())}>
      <DialogContent title={t("org.delete.title")} description={label ? t("org.delete.body", { label }) : undefined}>
        {error ? (
          <p role="alert" className="px-4 pt-2 text-danger">
            {error}
          </p>
        ) : null}
        <div className="flex justify-end gap-2 p-4">
          <DialogClose asChild>
            <Button variant="secondary" disabled={busy}>
              {t("common.cancel")}
            </Button>
          </DialogClose>
          <Button variant="danger" disabled={busy} onClick={() => void confirm()}>
            {t("org.delete")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
