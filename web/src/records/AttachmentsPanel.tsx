/** Panel samping "Lampiran" (CORE-ATT-01/02, ADR 0009): daftar, unggah banyak berkas, unduh, pratinjau, dan hapus. */
import type { components } from "@erp/api-client";
import { formatBytes, formatDateTime } from "@erp/i18n";
import { Badge, Button } from "@erp/ui";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import type { ChangeEvent } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { companyHeaders } from "./api";
import { DeleteFileDialog, PreviewDialog, previewKind } from "./AttachmentDialogs";
import { openDownload } from "./download";

type Attachment = components["schemas"]["AttachmentOut"];
const PAGE = 50;

interface Props {
  parentModel: string;
  id: string;
  companyId: string;
  canAttach: boolean;
  canDelete: boolean;
  /** Status persetujuan datanya; kosong bila modelnya tanpa persetujuan. */
  approval?: string;
}

/** Berkas tidak sampai ke penyimpanan (bukan jawaban API, jadi tanpa kode galat). */
class SendFailed extends Error {}

export function AttachmentsPanel({ parentModel, id, companyId, canAttach, canDelete, approval }: Props) {
  const { t, locale, timeZone } = useI18n();
  const { api: client } = useAuth();
  const errorMessage = useErrorMessage();
  const uid = useId();
  const [items, setItems] = useState<Attachment[] | null>(null);
  const [more, setMore] = useState(false);
  const [failed, setFailed] = useState(false);
  const [sending, setSending] = useState<string | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [done, setDone] = useState(0);
  const [open, setOpen] = useState<{ file: Attachment; action: "preview" | "delete" } | null>(null);
  const live = useRef(true);

  const api = useMemo(() => {
    const headers = companyHeaders(companyId);
    return {
      async list(page: number): Promise<Attachment[]> {
        const query = { parent_model: parentModel, parent_id: id, page, page_size: PAGE };
        return (await client.GET("/api/v1/attachments", { params: { query }, headers })).data!;
      },
      /** Tiket → PUT langsung ke penyimpanan → konfirmasi (server memeriksa isi berkas). */
      async send(file: File): Promise<void> {
        const body = { parent_model: parentModel, parent_id: id, filename: file.name, size_bytes: file.size };
        const { attachment, upload } = (await client.POST("/api/v1/attachments/uploads", { body, headers })).data!;
        const put = await fetch(upload.url, { method: upload.method, headers: upload.headers, body: file, credentials: "omit" }).catch(() => null);
        if (!put?.ok) throw new SendFailed();
        await client.POST("/api/v1/attachments/{attachment_id}/confirm", { params: { path: { attachment_id: attachment.id } }, headers });
      },
      async url(attachmentId: string): Promise<string> {
        const params = { path: { attachment_id: attachmentId } };
        return (await client.GET("/api/v1/attachments/{attachment_id}/download-url", { params, headers })).data!.url;
      },
      async read(attachmentId: string, signal: AbortSignal): Promise<Blob> {
        const answer = await fetch(await this.url(attachmentId), { credentials: "omit", cache: "no-store", signal });
        if (!answer.ok) throw new Error(String(answer.status));
        return answer.blob();
      },
      async remove(attachmentId: string): Promise<void> {
        await client.DELETE("/api/v1/attachments/{attachment_id}", { params: { path: { attachment_id: attachmentId } }, headers });
      },
    };
  }, [client, companyId, parentModel, id]);

  const load = useCallback(
    async (page: number) => {
      setFailed(false);
      try {
        const found = await api.list(page);
        if (!live.current) return;
        setItems((prev) => (page > 1 && prev ? [...prev, ...found] : found));
        setMore(found.length === PAGE);
      } catch {
        if (live.current) setFailed(true);
      }
    },
    [api],
  );

  useEffect(() => {
    live.current = true;
    void load(1);
    return () => {
      live.current = false;
    };
  }, [load]);

  const reason = (e: unknown) => (e instanceof SendFailed ? t("records.attachments.upload_error") : errorMessage(e));

  const choose = async (e: ChangeEvent<HTMLInputElement>) => {
    const files = [...(e.target.files ?? [])];
    e.target.value = ""; // berkas yang sama bisa dipilih lagi setelah gagal
    if (files.length === 0) return;
    setErrors([]);
    setDone(0);
    let count = 0;
    for (const file of files) {
      if (!live.current) return;
      setSending(file.name);
      try {
        await api.send(file);
        count += 1;
      } catch (error) {
        if (live.current) setErrors((prev) => [...prev, t("records.attachments.failed", { name: file.name, reason: reason(error) })]);
      }
    }
    if (!live.current) return;
    setSending(null);
    setDone(count);
    if (count > 0) void load(1);
  };

  const download = async (file: Attachment) => {
    setErrors([]);
    try {
      openDownload(await api.url(file.id));
    } catch (error) {
      setErrors([t("records.attachments.failed", { name: file.filename, reason: errorMessage(error) })]);
    }
  };

  const remove = async (file: Attachment) => {
    setDone(0);
    try {
      await api.remove(file.id);
      if (live.current) setOpen(null);
    } finally {
      if (live.current) void load(1); // ditolak pun daftarnya mungkin sudah berubah
    }
  };
  const close = () => setOpen(null);

  return (
    <aside aria-labelledby={`${uid}-title`} aria-busy={sending !== null} className="min-w-0 rounded-lg border border-border p-3">
      <h3 id={`${uid}-title`} className="mb-2 font-semibold">{t("records.side.attachments")}</h3>
      {items === null && !failed && <p role="status" className="text-muted">{t("page.loading")}</p>}
      {items?.length === 0 && <p className="text-muted">{t("records.attachments.empty")}</p>}
      {items && items.length > 0 && (
        <ul className="space-y-2">
          {items.map((file) => (
            <li key={file.id} className="border-b border-border pb-2 last:border-b-0">
              <button type="button" className="max-w-full break-words text-left text-primary underline" aria-label={t("records.attachments.download", { name: file.filename })}
                onClick={() => void download(file)}>
                {file.filename}
              </button>
              <p className="text-muted">
                {formatBytes(file.size_bytes, locale)}{" · "}
                <time dateTime={file.created_at}>{formatDateTime(file.created_at, timeZone, locale)}</time>
                {file.uploaded_by_name && <>{" · "}{file.uploaded_by_name}</>}
              </p>
              {file.added_after_approval && <Badge tone="warning">{t("records.attachments.late")}</Badge>}
              <div className="-ml-3 flex">
                {previewKind(file.content_type) && (
                  <Button variant="ghost" aria-label={t("records.attachments.preview_of", { name: file.filename })} onClick={() => setOpen({ file, action: "preview" })}>
                    {t("records.attachments.preview")}
                  </Button>
                )}
                {canDelete && approval !== "approved" && (
                  <Button variant="ghost" aria-label={t("records.attachments.delete_of", { name: file.filename })} onClick={() => setOpen({ file, action: "delete" })}>
                    {t("records.attachments.delete")}
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {failed && <p role="alert" className="text-danger">{t("records.attachments.load_error")}</p>}
      {(more || failed) && (
        <Button variant="secondary" className="mt-2" onClick={() => void load(failed ? 1 : Math.floor((items?.length ?? 0) / PAGE) + 1)}>
          {t(failed ? "audit.retry" : "audit.load_more")}
        </Button>
      )}
      {canAttach && (
        <div className="mt-3 flex flex-col gap-1">
          <label htmlFor={`${uid}-file`}>{t("records.attachments.add")}</label>
          {/* Input berkas bawaan browser juga menerima berkas yang diseret. */}
          <input id={`${uid}-file`} type="file" multiple disabled={sending !== null} onChange={(e) => void choose(e)} aria-describedby={`${uid}-hint`}
            className="w-full rounded-md border border-dashed border-border p-3" />
          <div id={`${uid}-hint`} className="space-y-1 text-muted">
            <p>{t("records.attachments.hint")}</p>
            {approval === "approved" && <p>{t("records.attachments.approved_note")}</p>}
            {approval && <p>{t("records.attachments.approver_note")}</p>}
          </div>
        </div>
      )}
      <p role="status" className="mt-2 break-words text-muted empty:hidden">
        {sending !== null ? t("records.attachments.sending", { name: sending }) : done > 0 ? t("records.attachments.done", { count: done }) : ""}
      </p>
      {errors.length > 0 && (
        <ul role="alert" className="mt-2 break-words text-danger">
          {errors.map((message, i) => <li key={i}>{message}</li>)}
        </ul>
      )}
      {open?.action === "preview" && (
        <PreviewDialog name={open.file.filename} type={open.file.content_type!} load={(signal) => api.read(open.file.id, signal)} onDownload={() => void download(open.file)} onClose={close} />
      )}
      {open?.action === "delete" && <DeleteFileDialog name={open.file.filename} approval={!!approval} onConfirm={() => remove(open.file)} onClose={close} />}
    </aside>
  );
}
