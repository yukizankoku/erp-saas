import { Button, Dialog, DialogContent } from "@erp/ui";
import { useEffect, useRef, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";

/** Hanya tipe yang pasti tidak menjalankan skrip di origin aplikasi: tanpa HTML dan SVG (ADR 0009). */
const PREVIEWS: Record<string, "image" | "pdf"> = {
  "image/png": "image",
  "image/jpeg": "image",
  "image/gif": "image",
  "image/webp": "image",
  "application/pdf": "pdf",
};
/** `type` = hasil deteksi server, bukan nama berkas atau header unduhan. */
export const previewKind = (type: string | null) => (type !== null && Object.hasOwn(PREVIEWS, type) ? PREVIEWS[type] : undefined);

interface PreviewProps {
  name: string;
  type: string;
  load: (signal: AbortSignal) => Promise<Blob>;
  onDownload: () => void;
  onClose: () => void;
}

/** Gambar tampil di sini; PDF dibuka di tab baru dengan penampil bawaan browser. */
export function PreviewDialog({ name, type, load, onDownload, onClose }: PreviewProps) {
  const { t } = useI18n();
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const loader = useRef(load);

  useEffect(() => {
    const stop = new AbortController();
    let made = "";
    loader.current(stop.signal).then(
      (blob) => {
        if (stop.signal.aborted) return;
        made = URL.createObjectURL(blob.slice(0, blob.size, type));
        setUrl(made);
      },
      () => stop.signal.aborted || setFailed(true),
    );
    return () => {
      stop.abort();
      // Tab PDF yang baru dibuka masih membacanya sebentar.
      if (made) setTimeout(() => URL.revokeObjectURL(made), 60_000);
    };
  }, [type]);

  return (
    <Dialog open onOpenChange={(o) => (o ? undefined : onClose())}>
      <DialogContent title={name} className="break-words sm:max-w-3xl">
        <div className="px-4 pt-3">
          {failed ? (
            <p role="alert" className="text-danger">{t("records.attachments.preview_error")}</p>
          ) : !url ? (
            <p role="status" className="text-muted">{t("page.loading")}</p>
          ) : previewKind(type) === "image" ? (
            <img src={url} alt={name} onError={() => setFailed(true)} className="mx-auto max-h-[60vh] max-w-full object-contain" />
          ) : (
            <a href={url} target="_blank" rel="noopener" className="text-primary underline">{t("records.attachments.open_pdf")}</a>
          )}
        </div>
        <div className="flex flex-wrap justify-end gap-2 p-4">
          <Button onClick={onDownload}>{t("records.attachments.download_btn")}</Button>
          <Button onClick={onClose}>{t("common.close")}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

interface DeleteProps {
  name: string;
  /** Data ini lewat persetujuan: yang menghapus ikut mengubah isinya. */
  approval: boolean;
  onConfirm: () => Promise<void>;
  onClose: () => void;
}

export function DeleteFileDialog({ name, approval, onConfirm, onClose }: DeleteProps) {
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
    }
  };
  return (
    <Dialog open onOpenChange={(o) => (o || busy ? undefined : onClose())}>
      <DialogContent title={t("records.attachments.delete_title", { name })} description={t("records.attachments.delete_body")} className="break-words">
        {approval && <p className="px-4 pt-2">{t("records.attachments.approver_note")}</p>}
        {error ? <p role="alert" className="px-4 pt-2 text-danger">{errorMessage(error)}</p> : null}
        <div className="flex justify-end gap-2 p-4">
          <Button disabled={busy} onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant="danger" disabled={busy} onClick={() => void confirm()}>{t("records.attachments.delete_confirm")}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
