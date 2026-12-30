import { ApiError } from "@erp/api-client";
import { formatDateTime } from "@erp/i18n";
import { Badge, Button, Select, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { CancelRequestDialog } from "../approval/CancelRequestDialog";
import { documentTypeName } from "../approval/documentType";
import { createApprovalApi, isReasonValid, isStatus, newIdempotencyKey } from "../approval/api";
import type { InboxItem, PendingItem, RequestDetail } from "../approval/api";
import { createFlowsApi } from "../approval/flowsApi";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden, useErrorMessage } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { safeLink } from "../notifications/api";
import { Link, useRouter } from "../router";

const PAGE_SIZE = 25;
type Kind = "approve" | "reject" | "return" | "comment";
const KNOWN_STATUS = ["pending", "approved", "rejected", "returned", "cancelled"];
const KNOWN_ACTION = ["submit", "approve", "reject", "return", "comment", "cancel"];
const shortId = (id: string) => id.slice(0, 8);

/**
 * Inbox approval (PRD §7.9): daftar menunggu aksi + detail + setujui/tolak/kembalikan/komentar/batalkan.
 * Pengelola alur juga bisa membuka semua yang menunggu (`?view=all`, #16). Tidak mengikuti perusahaan
 * aktif: semua perusahaan dalam cakupan pengguna tampil (#358). Backend otoritatif.
 */
export default function Approvals() {
  const { t, locale, timeZone } = useI18n();
  const fmt = (iso: string) => formatDateTime(iso, timeZone, locale);
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const api = useMemo(() => createApprovalApi(client), [client]);
  const { search, navigate } = useRouter();
  const { companies } = useCompany();
  const params = new URLSearchParams(search);
  const selectedId = params.get("id");
  const all = params.get("view") === "all";

  const [items, setItems] = useState<(InboxItem | PendingItem)[] | null>(null);
  const [canManage, setCanManage] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [docType, setDocType] = useState("");
  const [company, setCompanyFilter] = useState("");
  // Jenis dokumen dari alur approval yang boleh dilihat user; kosong = belum ada/gagal -> tanpa filter.
  const [typeOptions, setTypeOptions] = useState<string[]>([]);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [truncated, setTruncated] = useState(false);
  const [listState, setListState] = useState<"ok" | "forbidden" | "error">("ok");
  const [detail, setDetail] = useState<RequestDetail | null>(null);
  const [detailState, setDetailState] = useState<"loading" | "ok" | "forbidden" | "gone" | "error">("loading");
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState<string | null>(null);
  const [actionForbidden, setActionForbidden] = useState(false);
  const [message, setMessage] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const dseq = useRef(0);

  const loadList = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      try {
        const res = await (all ? api.pending : api.inbox)(nextPage, PAGE_SIZE, docType, company);
        if (mine !== seq.current) return;
        setCanManage("can_manage" in res ? res.can_manage : true);
        setItems((prev) => (nextPage > 1 && prev ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setTruncated("truncated" in res && res.truncated);
        // Alur milik perusahaan lain tidak ada di daftar alur; jenisnya diambil dari pengajuannya.
        setTypeOptions((prev) => [...new Set([...prev, ...res.items.map((r) => r.document_type)])]);
        setListState("ok");
      } catch (e) {
        if (mine !== seq.current) return;
        setListState(isForbidden(e) ? "forbidden" : "error");
        setItems((prev) => prev ?? []);
      }
    },
    [api, docType, company, all],
  );

  const inFlight = useRef(false);

  useEffect(() => {
    let alive = true;
    const flows = createFlowsApi(client);
    void (async () => {
      try {
        const types = new Set<string>();
        for (let page = 1; page <= 10; page++) {
          const res = await flows.list(page, 50);
          for (const f of res.items) types.add(f.document_type);
          if (!res.has_more) break;
        }
        if (alive) setTypeOptions((prev) => [...new Set([...prev, ...types])]);
      } catch {
        // Tanpa izin/gagal: daftar tetap bisa dipakai tanpa filter.
      }
    })();
    return () => {
      alive = false;
    };
  }, [client]);

  const loadDetail = useCallback(
    async (id: string) => {
      const mine = ++dseq.current;
      try {
        const d = await api.detail(id);
        if (mine !== dseq.current) return;
        setDetail(d);
        setDetailState(d ? "ok" : "error");
      } catch (e) {
        if (mine !== dseq.current) return;
        setDetail(null);
        setDetailState(isForbidden(e) ? "forbidden" : isStatus(e, 404) ? "gone" : "error");
      }
    },
    [api],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setItems(null);
    void loadList(1);
  }, [loadList]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setNote("");
    setNoteError(null);
    setMessage(null);
    setActionForbidden(false);
    setCancelling(false);
    if (!selectedId) {
      setDetail(null);
      return;
    }
    setDetailState("loading");
    void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  const open = (id: string | null, everything: boolean) => {
    const query = new URLSearchParams({ ...(everything ? { view: "all" } : {}), ...(id ? { id } : {}) }).toString();
    navigate(query ? `/approvals?${query}` : "/approvals");
  };
  const statusName = (s: string) => (KNOWN_STATUS.includes(s) ? t(`approvals.status.${s}`) : s);
  const actionName = (a: string) => (KNOWN_ACTION.includes(a) ? t(`approvals.action.${a}`) : a);

  const run = async (kind: Kind) => {
    if (!detail || busy || inFlight.current) return;
    const text = note.trim();
    if ((kind === "reject" || kind === "return") && !isReasonValid(text)) {
      setNoteError(t("approvals.err.reason_required"));
      return;
    }
    if (kind === "comment" && !text) {
      setNoteError(t("approvals.err.comment_required"));
      return;
    }
    setNoteError(null);
    setMessage(null);
    inFlight.current = true;
    setBusy(true);
    const id = detail.id;
    const level = detail.current_level;
    const key = newIdempotencyKey();
    try {
      if (kind === "approve") await api.approve(id, level, text || null, key);
      else if (kind === "reject") await api.reject(id, level, text, key);
      else if (kind === "return") await api.returnForRevision(id, level, text, key);
      else await api.comment(id, text);
      setNote("");
      setMessage({ tone: "ok", text: t(`approvals.done.${kind}`) });
      await Promise.all([loadDetail(id), loadList(1)]);
    } catch (err) {
      if (isStatus(err, 409)) {
        setMessage({ tone: "error", text: t(err instanceof ApiError && err.code === "approval.idempotency_mismatch" ? "approvals.err.idempotency" : "approvals.err.stale") });
        await Promise.all([loadDetail(id), loadList(1)]);
      } else if (isForbidden(err)) {
        if (kind !== "comment") setActionForbidden(true);
        setMessage({ tone: "error", text: t("approvals.err.forbidden_action") });
      } else if (isStatus(err, 422)) {
        const fe = err instanceof ApiError ? err.fieldErrors : [];
        const field = fe.map((f) => f.loc[f.loc.length - 1]).find((k) => k === "reason" || k === "comment" || k === "text");
        if (field || (err instanceof ApiError && (err.code === "approval.reason_required" || err.code === "approval.comment_invalid"))) {
          setNoteError(t("approvals.err.invalid_note"));
        } else setMessage({ tone: "error", text: errorMessage(err) });
      } else setMessage({ tone: "error", text: errorMessage(err) });
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const cancelRequest = async (id: string, reason: string | null) => {
    try {
      await api.cancel(id, reason);
      setMessage({ tone: "ok", text: t("approvals.done.cancel") });
    } catch (e) {
      if (!isStatus(e, 409)) throw e;
      setMessage({ tone: "error", text: t("approvals.err.stale") });
    }
    setCancelling(false);
    await Promise.all([loadDetail(id), loadList(1)]);
  };

  const typeName = (code: string) => documentTypeName(t, code);
  const docName = (r: InboxItem | PendingItem | RequestDetail) => r.document_label ?? `${typeName(r.document_type)} ${shortId(r.document_id)}`;
  const many = companies.length > 1;
  const companyName = (id: string | null) => (id ? (companies.find((c) => c.id === id)?.legal_name ?? shortId(id)) : "—");
  const types = (docType && !typeOptions.includes(docType) ? [docType, ...typeOptions] : typeOptions)
    .map((code) => ({ code, name: typeName(code) }))
    .sort((a, b) => a.name.localeCompare(b.name, locale));
  const pending = detail?.status === "pending";
  const canAct = pending && detail.can_decide && !actionForbidden;
  const canNote = canAct || (pending && detail.can_comment);
  const notice = message ? (
    <p role={message.tone === "error" ? "alert" : "status"} className={message.tone === "error" ? "text-danger" : "text-success"}>
      {message.text}
    </p>
  ) : null;

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("approvals.title")}</h1>
      <p className="text-muted">{t(all ? "approvals.intro_all" : "approvals.intro")}</p>
      {canManage || all ? (
        <div role="group" aria-label={t("approvals.view.label")} className="my-2 flex flex-wrap gap-2">
          {[false, true].map((everything) => (
            <Button key={String(everything)} variant={all === everything ? "primary" : "secondary"} aria-pressed={all === everything} onClick={() => open(null, everything)}>
              {t(everything ? "approvals.view.all" : "approvals.view.mine")}
            </Button>
          ))}
        </div>
      ) : null}

      {listState !== "forbidden" && (types.length > 0 || many) ? (
        <div className="my-3 flex flex-wrap items-end gap-3">
          {many ? (
            <div className="flex flex-col gap-1">
              <label htmlFor="appr-company">{t("approvals.col.company")}</label>
              <Select id="appr-company" value={company} onChange={(e) => setCompanyFilter(e.target.value)}>
                <option value="">{t("approvals.filter.all_companies")}</option>
                {companies.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.legal_name}
                  </option>
                ))}
              </Select>
            </div>
          ) : null}
          {types.length > 0 ? (
            <div className="flex flex-col gap-1">
              <label htmlFor="appr-type">{t("approvals.filter.type")}</label>
              <Select id="appr-type" value={docType} onChange={(e) => setDocType(e.target.value)}>
                <option value="">{t("approvals.filter.all")}</option>
                {types.map(({ code, name }) => (
                  <option key={code} value={code}>
                    {name}
                  </option>
                ))}
              </Select>
            </div>
          ) : null}
        </div>
      ) : null}
      {listState === "error" ? (
        <div role="alert" className="my-2 flex items-center gap-2 text-danger">
          {t("approvals.error")}
          <Button variant="secondary" onClick={() => void loadList(1)}>
            {t("approvals.retry")}
          </Button>
        </div>
      ) : null}
      {listState === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("approvals.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        listState === "error" || truncated ? null : docType || company ? (
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-muted">{t("approvals.filter.empty")}</p>
            <Button
              variant="secondary"
              onClick={() => {
                setDocType("");
                setCompanyFilter("");
              }}
            >
              {t("approvals.filter.clear")}
            </Button>
          </div>
        ) : (
          <p className="text-muted">{t(all ? "approvals.empty_all" : "approvals.empty")}</p>
        )
      ) : (
        <Table>
          <caption className="sr-only">{t("approvals.title")}</caption>
          <thead>
            <tr>
              <Th>{t("approvals.col.document")}</Th>
              {many ? <Th>{t("approvals.col.company")}</Th> : null}
              <Th>{t("approvals.col.level")}</Th>
              <Th>{t("approvals.col.submitter")}</Th>
              <Th>{t("approvals.col.date")}</Th>
              <Th>
                <span className="sr-only">{t("approvals.col.open")}</span>
              </Th>
            </tr>
          </thead>
          <tbody>
            {items.map((r) => (
              <tr key={r.id} aria-current={r.id === selectedId ? "true" : undefined}>
                <Td>{docName(r)}</Td>
                {many ? <Td>{companyName(r.company_id)}</Td> : null}
                <Td>
                  {t("approvals.level_of", { level: r.current_level, total: r.level_count })}
                  {"has_approver" in r && !r.has_approver ? (
                    <div className="mt-1">
                      <Badge tone="warning" className="whitespace-nowrap">
                        {t("approvals.stuck")}
                      </Badge>
                    </div>
                  ) : null}
                </Td>
                <Td title={r.submitted_by}>{r.submitted_by_name ?? shortId(r.submitted_by)}</Td>
                <Td>{fmt(r.submitted_at)}</Td>
                <Td>
                  <Button variant="secondary" onClick={() => open(r.id, all)} aria-label={t("approvals.open_for", { doc: docName(r) })}>
                    {t("approvals.open")}
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {truncated && listState === "ok" ? (
        <p role="status" className="mt-3 text-muted">
          {t("approvals.truncated")}
        </p>
      ) : null}
      {hasMore && listState !== "forbidden" ? (
        <Button className="mt-3" variant="secondary" onClick={() => void loadList(page + 1)}>
          {t("approvals.load_more")}
        </Button>
      ) : null}

      {selectedId ? (
        <section className="mt-6 max-w-3xl" aria-labelledby="appr-detail-title">
          <h2 id="appr-detail-title" className="text-lg font-semibold">
            {t("approvals.detail.title")}
          </h2>
          {detailState === "loading" ? (
            <p role="status" className="text-muted">
              {t("page.loading")}
            </p>
          ) : detailState === "forbidden" ? (
            <p role="alert" className="text-danger">
              {t("approvals.forbidden")}
            </p>
          ) : detailState === "gone" ? (
            // Setelah diputuskan, detail butuh izin melihat datanya (#310): hasil aksinya tetap disebut.
            <>
              {notice}
              <p className="text-muted">{t("approvals.detail.gone")}</p>
            </>
          ) : detailState === "error" || !detail ? (
            <p role="alert" className="text-danger">
              {t("approvals.detail.error")}
            </p>
          ) : (
            <>
              <dl className="my-2 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
                <dt className="text-muted">{t("approvals.col.document")}</dt>
                <dd>
                  {docName(detail)}
                  {(() => {
                    const link = safeLink(detail.link);
                    return link ? (
                      <>
                        {" "}
                        <Link className="underline" to={link}>
                          {t("approvals.open_document")}
                        </Link>
                      </>
                    ) : null;
                  })()}
                </dd>
                {many ? (
                  <>
                    <dt className="text-muted">{t("approvals.col.company")}</dt>
                    <dd>{companyName(detail.company_id)}</dd>
                  </>
                ) : null}
                <dt className="text-muted">{t("approvals.detail.status")}</dt>
                <dd>
                  <Badge tone={detail.status === "approved" ? "success" : detail.status === "pending" ? "info" : detail.status === "rejected" ? "danger" : "warning"}>{statusName(detail.status)}</Badge>
                </dd>
                <dt className="text-muted">{t("approvals.col.level")}</dt>
                <dd>{t("approvals.level_of", { level: detail.current_level, total: detail.level_count })}</dd>
                {detail.files_deleted ? (
                  <>
                    <dt className="text-muted">{t("records.side.attachments")}</dt>
                    <dd>
                      <Badge tone="warning">{t("approvals.detail.files_deleted", { count: detail.files_deleted })}</Badge>
                    </dd>
                  </>
                ) : null}
                <dt className="text-muted">{t("approvals.col.submitter")}</dt>
                <dd title={detail.submitted_by}>{detail.submitted_by_name ?? shortId(detail.submitted_by)}</dd>
                <dt className="text-muted">{t("approvals.col.date")}</dt>
                <dd>{fmt(detail.submitted_at)}</dd>
              </dl>

              <h3 className="mt-3 font-semibold">{t("approvals.history.title")}</h3>
              {detail.actions.length === 0 ? (
                <p className="text-muted">{t("approvals.history.empty")}</p>
              ) : (
                <ol className="my-1 flex flex-col gap-1">
                  {detail.actions.map((a) => (
                    <li key={a.id}>
                      <strong>{actionName(a.action)}</strong>
                      {a.level_no ? ` (${t("approvals.level_short", { level: a.level_no })})` : ""} — <span title={a.actor_user_id}>{a.actor_name ?? shortId(a.actor_user_id)}</span>, {fmt(a.created_at)}
                      {a.comment ? <p className="text-muted">{a.comment}</p> : null}
                    </li>
                  ))}
                </ol>
              )}

              {notice}
              {!pending ? <p className="text-muted">{t("approvals.not_pending")}</p> : null}
              {canNote ? (
                <div className="mt-3 flex flex-col gap-1">
                  <label htmlFor="appr-note">{t("approvals.note.label")}</label>
                  <textarea
                    id="appr-note"
                    rows={3}
                    maxLength={2000}
                    className="w-full rounded-md border border-border bg-surface p-2 text-fg aria-[invalid=true]:border-danger"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    aria-invalid={noteError ? true : undefined}
                    aria-describedby={noteError ? "appr-note-err" : canAct ? "appr-note-hint" : undefined}
                  />
                  {canAct ? (
                    <span id="appr-note-hint" className="text-muted">
                      {t("approvals.note.hint")}
                    </span>
                  ) : null}
                  {noteError ? (
                    <span id="appr-note-err" className="text-danger">
                      {noteError}
                    </span>
                  ) : null}
                  <div className="mt-2 flex flex-wrap gap-2">
                    {canAct ? (
                      <>
                        <Button variant="primary" disabled={busy} onClick={() => void run("approve")}>
                          {t("approvals.btn.approve")}
                        </Button>
                        <Button variant="danger" disabled={busy} onClick={() => void run("reject")}>
                          {t("approvals.btn.reject")}
                        </Button>
                        <Button variant="secondary" disabled={busy} onClick={() => void run("return")}>
                          {t("approvals.btn.return")}
                        </Button>
                      </>
                    ) : null}
                    {detail.can_comment ? (
                      <Button variant="secondary" disabled={busy} onClick={() => void run("comment")}>
                        {t("approvals.btn.comment")}
                      </Button>
                    ) : null}
                  </div>
                </div>
              ) : null}
              {pending && detail.cancel_as ? (
                <div className="mt-3 flex flex-col items-start gap-1 border-t border-border pt-3">
                  <p className="text-muted">{t(`approvals.cancel.intro_${detail.cancel_as}`)}</p>
                  <Button variant="secondary" disabled={busy} onClick={() => setCancelling(true)}>
                    {t("approvals.btn.cancel")}
                  </Button>
                </div>
              ) : null}
              {pending && detail.cancel_as && cancelling ? (
                <CancelRequestDialog
                  document={docName(detail)}
                  reasonRequired={detail.cancel_as === "manager"}
                  onCancelRequest={(reason) => cancelRequest(detail.id, reason)}
                  onClose={() => setCancelling(false)}
                />
              ) : null}
            </>
          )}
        </section>
      ) : null}
    </div>
  );
}
