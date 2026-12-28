import { ApiError } from "@erp/api-client";
import { catalogs } from "@erp/i18n";
import { Button, Dialog, DialogContent } from "@erp/ui";
import { useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";

interface Props {
  name: string;
  onConfirm: () => Promise<void>;
  onClose: () => void;
  /** Peran diubah orang lain: pemanggil memuat ulang; dialog tetap terbuka dengan pesannya. */
  onStale: () => void;
}

/** Konfirmasi hapus peran (#271). Peran tidak masuk Recycle Bin; yang masih dipakai ditolak server. */
export function DeleteRoleDialog({ name, onConfirm, onClose, onStale }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
    } catch (e) {
      setError(e);
      setBusy(false);
      if (e instanceof ApiError && e.code === "record.version_conflict") onStale();
    }
  };
  const places = error instanceof ApiError && error.code === "iam.role_in_use" ? error.fieldErrors : [];

  return (
    <Dialog open onOpenChange={(o) => (o || busy ? undefined : onClose())}>
      <DialogContent title={t("iam.roles.delete.title", { name })} description={t("iam.roles.delete.body")}>
        {error ? (
          <div role="alert" className="px-4 pt-2 text-danger">
            {errorMessage(error)}
            {places.length > 0 ? (
              <ul className="list-disc pl-5">
                {places.map((p) => {
                  const key = `iam.roles.used_by.${p.type}`;
                  return <li key={p.type}>{key in catalogs.id ? t(key) : p.msg}</li>;
                })}
              </ul>
            ) : null}
          </div>
        ) : null}
        <div className="flex justify-end gap-2 p-4">
          <Button variant="secondary" disabled={busy} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button variant="danger" disabled={busy} onClick={() => void confirm()}>
            {t("iam.roles.delete")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
