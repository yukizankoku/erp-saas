import { formatDateTime } from "@erp/i18n";
import { Button, Dialog, DialogClose, DialogContent, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import { createRecycleApi, isForbidden } from "../recycle/api";
import type { DeletedItem } from "../recycle/api";

const PAGE_SIZE = 50;
/** Jenis recyclable saat ini (opt-in backend); jenis lain tetap tampil dengan nama teknisnya. */
const MODELS = ["companies", "branches", "warehouses"];
const short = (id: string): string => id.slice(0, 8);

export default function RecycleBin() {
  const { t, locale, timeZone } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createRecycleApi(client), [client]);
  const [model, setModel] = useState("");
  const [items, setItems] = useState<DeletedItem[] | null>(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const [target, setTarget] = useState<DeletedItem | null>(null);
  const [busy, setBusy] = useState(false);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [notice, setNotice] = useState(false);
  const lastPage = useRef(1); // halaman yang terakhir diminta (untuk coba lagi)
  const seq = useRef(0); // id request terbaru; respons basi (filter berganti) diabaikan

  const load = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      lastPage.current = nextPage;
      try {
        const res = await api.list({ model, page: nextPage, pageSize: PAGE_SIZE });
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setState("ok");
      } catch (e) {
        if (mine !== seq.current) return;
        setState(isForbidden(e) ? "forbidden" : "error");
        setItems((prev) => prev ?? []);
      }
    },
    [api, model],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setItems(null);
    void load(1);
  }, [load]);

  const modelName = (m: string): string => (MODELS.includes(m) ? t(`recycle.model.${m}`) : m);
  const labelOf = (i: DeletedItem): string => i.label ?? t("recycle.no_label");

  const confirm = async () => {
    if (!target) return;
    setBusy(true);
    setRestoreError(null);
    try {
      await api.restore(target);
      setTarget(null);
      setNotice(true);
      await load(1);
    } catch (e) {
      setRestoreError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("recycle.title")}</h1>
      <p className="text-muted">{t("recycle.intro")}</p>
      <div className="my-3 flex flex-wrap items-center gap-2">
        <label htmlFor="recycle-model">{t("recycle.filter.model")}</label>
        <Select id="recycle-model" value={model} onChange={(e) => setModel(e.target.value)}>
          <option value="">{t("recycle.filter.all")}</option>
          {MODELS.map((m) => (
            <option key={m} value={m}>
              {t(`recycle.model.${m}`)}
            </option>
          ))}
        </Select>
      </div>
      {notice ? (
        <p role="status" className="mb-2 text-success">
          {t("recycle.restored")}
        </p>
      ) : null}
      {state === "error" ? (
        <div role="alert" className="mb-2 flex items-center gap-2 text-danger">
          {t("recycle.error")}
          <Button variant="secondary" onClick={() => void load(lastPage.current)}>
            {t("recycle.retry")}
          </Button>
        </div>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("recycle.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : (
        <p className="text-muted">{t("recycle.empty")}</p>
        )
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("recycle.col.model")}</Th>
              <Th>{t("recycle.col.label")}</Th>
              <Th>{t("recycle.col.deleted_by")}</Th>
              <Th>{t("recycle.col.deleted_at")}</Th>
              <Th>{t("recycle.col.purge_at")}</Th>
              <Th>{t("recycle.col.actions")}</Th>
            </tr>
          </thead>
          <tbody>
            {items.map((i) => (
              <tr key={`${i.model}:${i.id}`}>
                <Td>{modelName(i.model)}</Td>
                <Td>{labelOf(i)}</Td>
                <Td title={i.deleted_by ?? undefined}>{i.deleted_by ? short(i.deleted_by) : "—"}</Td>
                <Td>{formatDateTime(i.deleted_at, timeZone, locale)}</Td>
                <Td>{i.purge_at ? formatDateTime(i.purge_at, timeZone, locale) : t("recycle.purge_never")}</Td>
                <Td>
                  <Button
                    variant="secondary"
                    aria-label={t("recycle.restore_aria", { label: labelOf(i) })}
                    onClick={() => {
                      setRestoreError(null);
                      setNotice(false);
                      setTarget(i);
                    }}
                  >
                    {t("recycle.restore")}
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {hasMore && state !== "forbidden" ? (
        <Button className="mt-3" variant="secondary" onClick={() => void load(page + 1)}>
          {t("recycle.load_more")}
        </Button>
      ) : null}
      <Dialog open={target !== null} onOpenChange={(o) => (o || busy ? undefined : setTarget(null))}>
        <DialogContent
          title={t("recycle.confirm.title")}
          description={target ? t("recycle.confirm.body", { label: labelOf(target), model: modelName(target.model) }) : undefined}
        >
          {restoreError ? (
            <p role="alert" className="px-4 pt-2 text-danger">
              {restoreError}
            </p>
          ) : null}
          <div className="flex justify-end gap-2 p-4">
            <DialogClose asChild>
              <Button variant="secondary" disabled={busy}>
                {t("common.cancel")}
              </Button>
            </DialogClose>
            <Button disabled={busy} onClick={() => void confirm()}>
              {t("recycle.restore")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
