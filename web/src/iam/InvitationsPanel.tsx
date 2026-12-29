import { formatDateTime } from "@erp/i18n";
import { Badge, Button, Dialog, DialogContent, Input, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useRef, useState } from "react";

import { isForbidden, useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { IamApi, Invitation, InvitationCreate, InvitationLink } from "./api";
import { InviteForm } from "./InviteForm";
import { useSubmit } from "./useSubmit";

const PAGE_SIZE = 50;

/** Tautan hanya bisa dilihat sekali. Disalin lewat klik tersendiri: menyalin otomatis ditolak sebagian browser. */
function LinkDialog({ email, link, onClose }: { email: string; link: InvitationLink; onClose: () => void }) {
  const { t, locale, timeZone } = useI18n();
  const [copied, setCopied] = useState<boolean | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link.url);
      setCopied(true);
    } catch {
      field.current?.select();
      setCopied(false);
    }
  };
  return (
    <Dialog open onOpenChange={(o) => (o ? undefined : onClose())}>
      <DialogContent title={t("iam.invites.link.title")} description={t("iam.invites.link.body", { email, date: formatDateTime(link.expires_at, timeZone, locale) })}>
        <div className="flex flex-col gap-2 p-4">
          <label htmlFor="invite-link">{t("iam.invites.link.label")}</label>
          <Input ref={field} id="invite-link" readOnly value={link.url} onFocus={(e) => e.target.select()} />
          <p role="status" className={copied === false ? "text-warning" : "text-success"}>
            {copied === null ? "" : t(copied ? "iam.invites.link.copied" : "iam.invites.link.copy_failed")}
          </p>
        </div>
        <div className="flex justify-end gap-2 p-4 pt-0">
          <Button onClick={onClose}>{t("common.close")}</Button>
          <Button variant="primary" onClick={() => void copy()}>
            {t("iam.invites.link.copy")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Undangan yang belum diterima dan form undang. Tanpa undangan dan tanpa izin mengundang: tidak tampil. */
export function InvitationsPanel({ api }: { api: IamApi }) {
  const { t, locale, timeZone } = useI18n();
  const errorMessage = useErrorMessage();
  const [items, setItems] = useState<Invitation[]>([]);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState<unknown>(null);
  /** `null` = paket baca-saja: undangan hanya bisa dicabut (ADR 0008). */
  const [canInvite, setCanInvite] = useState<boolean | null>(false);
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [link, setLink] = useState<{ email: string; link: InvitationLink } | null>(null);
  const [revoking, setRevoking] = useState<Invitation | null>(null);
  const [now, setNow] = useState(0);
  const action = useSubmit();
  const seq = useRef(0);

  const load = useCallback(
    async (nextPage: number) => {
      const mine = ++seq.current;
      try {
        const res = await api.invitations(nextPage, PAGE_SIZE);
        if (mine !== seq.current) return;
        setItems((prev) => (nextPage > 1 ? [...prev, ...res.items] : res.items));
        setPage(nextPage);
        setHasMore(res.has_more);
        setNow(Date.now());
        setError(null);
      } catch (e) {
        if (mine === seq.current) setError(e);
      }
    },
    [api],
  );
  const start = useCallback(async () => {
    await load(1);
    try {
      setCanInvite(await api.canInvite());
    } catch (e) {
      setError(e);
    }
  }, [api, load]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void start();
  }, [start]);

  const reset = () => {
    setNotice(null);
    action.clear();
  };
  const create = async (body: InvitationCreate) => {
    reset();
    const created = await api.invite(body);
    setCreating(false);
    setNotice(t(body.send_email ? "iam.invites.done.sent" : "iam.invites.done.created", { email: created.email }));
    // Form sudah ditutup, jadi galat tautan ditampilkan di panel.
    void action.run(async () => {
      try {
        if (!body.send_email) setLink({ email: created.email, link: await api.invitationLink(created.id) });
      } finally {
        await load(1);
      }
    });
  };
  const run = (work: () => Promise<void>) => {
    reset();
    void action.run(work);
  };

  if (isForbidden(error)) return null; // daftar anggota di bawah sudah menampilkan galat izinnya
  if (!error && items.length === 0 && canInvite === false) return null;
  return (
    <section aria-labelledby="invites-title" className="my-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="invites-title" className="text-lg font-semibold">
          {t("iam.invites.title")}
        </h2>
        {canInvite && !creating ? (
          <Button
            variant="primary"
            onClick={() => {
              reset();
              setCreating(true);
            }}
          >
            {t("iam.invites.new")}
          </Button>
        ) : null}
      </div>
      {notice ? (
        <p role="status" className="my-2 text-success">
          {notice}
        </p>
      ) : null}
      {canInvite === null ? <p className="my-2 text-warning">{t("iam.invites.read_only")}</p> : null}
      {error ? (
        <div role="alert" className="my-2 flex flex-wrap items-center gap-2 text-danger">
          {errorMessage(error)}
          <Button onClick={() => void start()}>{t("org.retry")}</Button>
        </div>
      ) : null}
      {action.error && !revoking ? (
        <p role="alert" className="my-2 text-danger">
          {action.error}
        </p>
      ) : null}
      {creating ? <InviteForm api={api} onSubmit={create} onCancel={() => setCreating(false)} /> : null}
      {items.length > 0 ? (
        <div className="my-3">
          <Table>
            <thead>
              <tr>
                <Th>{t("auth.email")}</Th>
                <Th>{t("iam.members.col.roles")}</Th>
                <Th>{t("iam.invites.col.expires")}</Th>
                <Th>{t("org.col.actions")}</Th>
              </tr>
            </thead>
            <tbody>
              {items.map((i) => (
                <tr key={i.id}>
                  <Td>
                    <div>{i.email}</div>
                    {i.invited_by_name ? <div className="text-muted">{t("iam.invites.by", { name: i.invited_by_name })}</div> : null}
                  </Td>
                  <Td>{i.roles.map((r) => r.name).join(", ") || t("iam.members.no_roles")}</Td>
                  <Td>
                    {!i.expires_at ? (
                      <Badge tone="neutral">{t("iam.invites.not_sent")}</Badge>
                    ) : Date.parse(i.expires_at) <= now ? (
                      <Badge tone="warning">{t("iam.invites.expired")}</Badge>
                    ) : (
                      formatDateTime(i.expires_at, timeZone, locale)
                    )}
                  </Td>
                  <Td>
                    {canInvite === false ? null : (
                      <div className="flex gap-2 whitespace-nowrap">
                        {canInvite ? (
                          <>
                            <Button
                              disabled={action.busy}
                              aria-label={t("iam.invites.link_for", { email: i.email })}
                              onClick={() =>
                                run(async () => {
                                  setLink({ email: i.email, link: await api.invitationLink(i.id) });
                                  await load(1);
                                })
                              }
                            >
                              {t("iam.invites.link")}
                            </Button>
                            <Button
                              disabled={action.busy}
                              aria-label={t("iam.invites.resend_for", { email: i.email })}
                              onClick={() =>
                                run(async () => {
                                  await api.resendInvitation(i.id);
                                  setNotice(t("iam.invites.done.sent", { email: i.email }));
                                  await load(1);
                                })
                              }
                            >
                              {t("iam.invites.resend")}
                            </Button>
                          </>
                        ) : null}
                        <Button
                          variant="danger"
                          disabled={action.busy}
                          aria-label={t("iam.invites.revoke_for", { email: i.email })}
                          onClick={() => {
                            reset();
                            setRevoking(i);
                          }}
                        >
                          {t("iam.invites.revoke")}
                        </Button>
                      </div>
                    )}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {hasMore ? (
            <Button className="mt-3" onClick={() => void load(page + 1)}>
              {t("org.load_more")}
            </Button>
          ) : null}
        </div>
      ) : null}
      {link ? <LinkDialog email={link.email} link={link.link} onClose={() => setLink(null)} /> : null}
      <Dialog open={revoking !== null} onOpenChange={(o) => (o || action.busy ? undefined : setRevoking(null))}>
        <DialogContent title={t("iam.invites.revoke.title", { email: revoking?.email ?? "" })} description={t("iam.invites.revoke.body")}>
          {action.error ? (
            <p role="alert" className="px-4 pt-2 text-danger">
              {action.error}
            </p>
          ) : null}
          <div className="flex justify-end gap-2 p-4">
            <Button onClick={() => setRevoking(null)} disabled={action.busy}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="danger"
              disabled={action.busy}
              onClick={() =>
                run(async () => {
                  if (!revoking) return;
                  await api.revokeInvitation(revoking.id);
                  setRevoking(null);
                  setNotice(t("iam.invites.done.revoked", { email: revoking.email }));
                  await load(1);
                })
              }
            >
              {t("iam.invites.revoke")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </section>
  );
}
