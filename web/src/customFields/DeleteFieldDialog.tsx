import { ApiError } from "@erp/api-client";
import { formatNumber } from "@erp/i18n";
import { Button, Dialog, DialogContent } from "@erp/ui";
import { useEffect, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { DefinitionUsage } from "./api";

interface Props {
  name: string;
  usage: () => Promise<DefinitionUsage>;
  onConfirm: () => Promise<void>;
  onClose: () => void;
  /** Field diubah orang lain: pemanggil memuat ulang; dialog tetap terbuka dengan pesannya. */
  onStale: () => void;
}

/** Konfirmasi hapus field kustom, dengan jumlah data yang sudah mengisinya. */
export function DeleteFieldDialog({ name, usage, onConfirm, onClose, onStale }: Props) {
  const { t, locale } = useI18n();
  const errorMessage = useErrorMessage();
  const [count, setCount] = useState<DefinitionUsage | "error" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    let alive = true;
    usage().then(
      (u) => alive && setCount(u),
      () => alive && setCount("error"),
    );
    return () => {
      alive = false;
    };
    // hanya saat dialog dibuka (dipasang ulang per field)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
  const filled = () => {
    if (count === null) return t("custom_fields.delete.counting");
    if (count === "error") return t("custom_fields.delete.unknown");
    if (count.count === 0) return t("custom_fields.delete.unused");
    return t(count.capped ? "custom_fields.delete.used_many" : "custom_fields.delete.used", { count: formatNumber(count.count, locale) });
  };

  return (
    <Dialog open onOpenChange={(o) => (o || busy ? undefined : onClose())}>
      <DialogContent title={t("custom_fields.delete.title", { name })} description={t("custom_fields.delete.body")}>
        <p role="status" className="px-4 pt-2 font-semibold">
          {filled()}
        </p>
        {error ? (
          <p role="alert" className="px-4 pt-2 text-danger">
            {errorMessage(error)}
          </p>
        ) : null}
        <div className="flex justify-end gap-2 p-4">
          <Button variant="secondary" disabled={busy} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button variant="danger" disabled={busy || count === null} onClick={() => void confirm()}>
            {t("custom_fields.delete.confirm")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
