import { ApiError } from "@erp/api-client";
import { Button, Dialog, DialogContent } from "@erp/ui";
import { useEffect, useRef, useState } from "react";

import { entityName } from "../audit/api";
import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { Row } from "./meta";

/** Batas ADR 0019 §3 untuk aksi atas baris terpilih. */
export const BULK_MAX = 200;
const PARALLEL = 4;
/** Penolakan untuk baris itu saja (tidak ada, masih dipakai, versi basi, terkunci, di luar cakupan); galat lain berlaku untuk semua baris. */
const perRow = (e: unknown): e is ApiError => e instanceof ApiError && ([404, 409, 412, 422].includes(e.status) || e.code === "scope.denied");

interface Props {
  rows: Row[];
  titleOf: (row: Row) => string;
  /** Hapus satu record; versinya dari baris yang dilihat pengguna. */
  remove: (row: Row) => Promise<void>;
  /** Setelah dialog ditutup dan sesuatu sudah dicoba: muat ulang daftar; `rest` = baris yang belum sempat diproses. */
  onDone: (deleted: Row[], rest: Row[]) => void;
}

interface Result {
  deleted: Row[];
  failed: { row: Row; error: unknown }[];
  /** Galat yang menghentikan semuanya (mis. izin dicabut, jaringan putus). */
  stopped?: unknown;
}

/** Tombol dan dialog hapus untuk baris terpilih: satu permintaan per record, jadi semua aturan server tetap berlaku. */
export function BulkDelete({ rows, titleOf, remove, onDone }: Props) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const [target, setTarget] = useState<Row[] | null>(null);
  const [result, setResult] = useState<Result>({ deleted: [], failed: [] });
  const [phase, setPhase] = useState<"ask" | "run" | "done">("ask");
  const halt = useRef(false);
  useEffect(() => () => { halt.current = true; }, []);

  const total = target?.length ?? 0;
  const processed = result.deleted.length + result.failed.length;

  const open = () => {
    setResult({ deleted: [], failed: [] });
    setPhase("ask");
    setTarget(rows);
  };
  const run = async () => {
    const queue = [...target!];
    const out: Result = { deleted: [], failed: [] };
    halt.current = false;
    setPhase("run");
    const lane = async () => {
      for (let row = queue.shift(); row; row = queue.shift()) {
        try {
          await remove(row);
          out.deleted.push(row);
        } catch (error) {
          if (perRow(error)) out.failed.push({ row, error });
          else {
            out.stopped ??= error;
            halt.current = true;
          }
        }
        setResult({ ...out });
        if (halt.current) return;
      }
    };
    await Promise.all(Array.from({ length: PARALLEL }, lane));
    setPhase("done");
  };
  const close = () => {
    const tried = new Set([...result.deleted, ...result.failed.map((f) => f.row)]);
    const all = target ?? [];
    setTarget(null);
    if (phase === "done") onDone(result.deleted, all.filter((r) => !tried.has(r)));
  };

  const reason = (error: unknown) => {
    const kinds = error instanceof ApiError && error.code === "record.in_use" ? error.fieldErrors.map((f) => entityName(String(f.loc.at(-1) ?? ""), t)) : [];
    return errorMessage(error) + (kinds.length ? ` (${kinds.join(", ")})` : "");
  };
  const tooMany = rows.length > BULK_MAX;

  return (
    <>
      <Button variant="danger" disabled={tooMany} onClick={open}>{t("records.bulk.delete")}</Button>
      {tooMany && <span>{t("records.bulk.max", { max: BULK_MAX })}</span>}
      <Dialog open={target !== null} onOpenChange={(o) => (o || phase === "run" ? undefined : close())}>
        <DialogContent title={t(phase === "done" ? "records.bulk.result" : "records.bulk.title", { count: total })}
          description={phase === "ask" ? t("records.bulk.body") : undefined}>
          <div className="flex flex-col gap-3 p-4">
            {phase === "ask" && (
              <ul tabIndex={0} aria-label={t("records.bulk.list")} className="max-h-60 list-disc overflow-auto rounded-md border border-border py-2 pl-8 pr-3">
                {target?.map((row) => <li key={String(row.id)}>{titleOf(row)}</li>)}
              </ul>
            )}
            {phase === "run" && (
              <div role="status">
                {t("records.bulk.progress", { done: processed, total })}
                <progress className="mt-2 block w-full" max={total} value={processed} aria-hidden="true" />
              </div>
            )}
            {phase === "done" && (
              <div role="status" className="flex flex-col gap-2">
                {(result.deleted.length > 0 || result.failed.length === 0) && <p>{t("records.bulk.deleted", { count: result.deleted.length })}</p>}
                {result.failed.length > 0 && (
                  <div>
                    <p className="text-danger">{t("records.bulk.failed", { count: result.failed.length })}</p>
                    <ul tabIndex={0} aria-label={t("records.bulk.failed", { count: result.failed.length })} className="mt-1 max-h-60 list-disc overflow-auto pl-5">
                      {result.failed.map(({ row, error }) => <li key={String(row.id)}><strong>{titleOf(row)}</strong>: {reason(error)}</li>)}
                    </ul>
                  </div>
                )}
                {result.stopped !== undefined && <p className="text-danger">{reason(result.stopped)}</p>}
                {processed < total && <p>{t("records.bulk.rest", { count: total - processed })}</p>}
              </div>
            )}
            <div className="flex justify-end gap-2">
              {phase === "ask" && <Button variant="secondary" onClick={close}>{t("common.cancel")}</Button>}
              {phase === "ask" && <Button variant="danger" onClick={() => void run()}>{t("records.bulk.confirm", { count: total })}</Button>}
              {phase === "run" && <Button variant="secondary" onClick={() => { halt.current = true; }}>{t("records.bulk.stop")}</Button>}
              {phase === "done" && <Button variant="primary" onClick={close}>{t("common.close")}</Button>}
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
