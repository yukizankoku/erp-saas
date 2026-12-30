import { formatDateTime, startOfDay } from "@erp/i18n";
import { Button, Input, Select, Table, Td, Th } from "@erp/ui";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AUDIT_ACTIONS, changeRows, createAuditApi, entityName, namedEntities } from "../audit/api";
import type { AuditEvent, Shown } from "../audit/api";
import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";

const PAGE_SIZE = 50;
const SOURCES = ["ui", "api", "sync", "import", "system"];
const NO_FILTER = { company: "", action: "", entity: "", from: "", to: "" };

/** Batas tahun API (1970..9000); tanggal yang sedang diketik bisa bertahun 0002. */
const validDate = (d: string): boolean => d === "" || (d.length === 10 && d >= "1970-01-02" && d <= "8999-12-31");
const short = (id: string): string => id.slice(0, 8);

/**
 * Log audit (CORE-AUD-02/04): read-only, terbaru dulu, dibatasi scope user dan retensi paket oleh backend.
 * Tidak mengikuti company aktif (#357): perubahan role, anggota, dan data perusahaan tidak punya company.
 */
export default function AuditLog() {
  const { t, locale, timeZone } = useI18n();
  const { api: client } = useAuth();
  const { companies } = useCompany();
  const api = useMemo(() => createAuditApi(client), [client]);
  const [filter, setFilter] = useState(NO_FILTER);
  const [items, setItems] = useState<AuditEvent[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0); // id request terbaru; respons basi (filter berganti) diabaikan
  const badRange =
    !validDate(filter.from) || !validDate(filter.to) || (filter.from !== "" && filter.to !== "" && filter.from > filter.to);

  const load = useCallback(
    async (cursor?: string) => {
      const mine = ++seq.current;
      setBusy(true);
      try {
        const res = await api.events({
          action: filter.action,
          entityType: filter.entity,
          companyId: filter.company,
          from: filter.from ? startOfDay(filter.from, timeZone).toISOString() : undefined,
          to: filter.to ? startOfDay(filter.to, timeZone, 1).toISOString() : undefined,
          cursor,
          limit: PAGE_SIZE,
        });
        if (mine !== seq.current) return;
        setItems((prev) => (cursor && prev ? [...prev, ...res.items] : res.items));
        setNext(res.next_cursor);
        setState("ok");
      } catch (e) {
        if (mine !== seq.current) return;
        setState(isForbidden(e) ? "forbidden" : "error");
      } finally {
        if (mine === seq.current) setBusy(false);
      }
    },
    [api, filter, timeZone],
  );

  useEffect(() => {
    seq.current++; // batalkan respons filter sebelumnya
    /* eslint-disable react-hooks/set-state-in-effect */
    setItems(null);
    setNext(null);
    setOpen(null);
    setState("ok");
    setBusy(false);
    if (!badRange) void load();
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [load, badRange]);

  const set = (k: keyof typeof NO_FILTER) => (e: { target: { value: string } }) => setFilter((p) => ({ ...p, [k]: e.target.value }));
  const filtered = Object.values(filter).some(Boolean);
  const actionName = (a: string): string => (AUDIT_ACTIONS.includes(a) ? t(`audit.action.${a}`) : a);
  const nameOf = (e: string): string => entityName(e, t);
  const entities = useMemo(() => namedEntities().map((e) => ({ key: e, name: entityName(e, t) })).sort((a, b) => a.name.localeCompare(b.name, locale)), [t, locale]);
  const value = (v: Shown) =>
    v.kind === "text" ? v.text : <span className="text-muted">{t(v.kind === "redacted" ? "audit.redacted" : "audit.empty_value")}</span>;

  const details = (i: AuditEvent) => {
    const rows = changeRows(i.changes);
    const diff = rows.some((r) => r.diff);
    return (
      <div className="flex flex-col gap-2">
        <dl className="flex flex-wrap gap-x-6 gap-y-1">
          {(
            [
              ["audit.company", companies.find((c) => c.id === i.company_id)?.legal_name],
              ["audit.record_id", i.entity_id],
              ["audit.ip", i.ip],
              ["audit.user_agent", i.user_agent],
            ] as const
          ).map(([k, v]) =>
            v ? (
              <div key={k} className="flex gap-1">
                <dt className="text-muted">{t(k)}:</dt>
                <dd className="break-all">{v}</dd>
              </div>
            ) : null,
          )}
        </dl>
        {rows.length === 0 ? (
          <p className="text-muted">{t("audit.no_changes")}</p>
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>{t("audit.field")}</Th>
                {diff ? <Th>{t("audit.old")}</Th> : null}
                <Th>{t(diff ? "audit.new" : "audit.value")}</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.field}>
                  <Td>{r.field}</Td>
                  {diff ? <Td className="break-all">{r.old ? value(r.old) : "—"}</Td> : null}
                  <Td className="break-all">{value(r.new)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </div>
    );
  };

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("audit.title")}</h1>
      <p className="text-muted">{t("audit.intro")}</p>
      <div className="my-3 flex flex-wrap items-end gap-3">
        {companies.length > 1 ? (
          <div className="flex flex-col gap-1">
            <label htmlFor="audit-company">{t("audit.company")}</label>
            <Select id="audit-company" value={filter.company} onChange={set("company")}>
              <option value="">{t("audit.filter.all")}</option>
              {companies.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.legal_name}
                </option>
              ))}
            </Select>
          </div>
        ) : null}
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-action">{t("audit.filter.action")}</label>
          <Select id="audit-action" value={filter.action} onChange={set("action")}>
            <option value="">{t("audit.filter.all")}</option>
            {AUDIT_ACTIONS.map((a) => (
              <option key={a} value={a}>
                {actionName(a)}
              </option>
            ))}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-entity">{t("audit.filter.entity")}</label>
          <Select id="audit-entity" value={filter.entity} onChange={set("entity")}>
            <option value="">{t("audit.filter.all")}</option>
            {entities.map((e) => (
              <option key={e.key} value={e.key}>
                {e.name}
              </option>
            ))}
          </Select>
        </div>
        {(["from", "to"] as const).map((k) => (
          <div key={k} className="flex flex-col gap-1">
            <label htmlFor={`audit-${k}`}>{t(`audit.filter.${k}`)}</label>
            <Input
              id={`audit-${k}`}
              type="date"
              value={filter[k]}
              onChange={set(k)}
              aria-invalid={badRange || undefined}
              aria-describedby={badRange ? "audit-range-err" : undefined}
            />
          </div>
        ))}
        {filtered ? (
          <Button variant="ghost" onClick={() => setFilter(NO_FILTER)}>
            {t("audit.filter.reset")}
          </Button>
        ) : null}
      </div>
      {badRange ? (
        <p id="audit-range-err" role="alert" className="text-danger">
          {t("audit.filter.bad_range")}
        </p>
      ) : state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("audit.forbidden")}
        </p>
      ) : (
        <>
          {state === "error" && items === null ? (
            <div role="alert" className="mb-2 flex items-center gap-2 text-danger">
              {t("audit.error")}
              <Button variant="secondary" disabled={busy} onClick={() => void load()}>
                {t("audit.retry")}
              </Button>
            </div>
          ) : null}
          {items === null ? (
            state === "error" ? null : (
              <p role="status" className="text-muted">
                {t("page.loading")}
              </p>
            )
          ) : items.length === 0 ? (
            <p role="status" className="text-muted">
              {t(filtered ? "audit.empty_filtered" : "audit.empty")}
            </p>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>{t("audit.col.time")}</Th>
                  <Th>{t("audit.col.actor")}</Th>
                  <Th>{t("audit.col.action")}</Th>
                  <Th>{t("audit.col.entity")}</Th>
                  <Th>{t("audit.col.source")}</Th>
                  <Th>{t("audit.col.details")}</Th>
                </tr>
              </thead>
              <tbody>
                {items.map((i) => {
                  const time = formatDateTime(i.occurred_at, timeZone, locale);
                  const expanded = open === i.id;
                  return (
                    <Fragment key={i.id}>
                      <tr>
                        <Td>{time}</Td>
                        <Td title={i.actor_user_id ?? undefined}>
                          {i.actor_name ?? (i.actor_user_id ? short(i.actor_user_id) : t("audit.system"))}
                        </Td>
                        <Td>{actionName(i.action)}</Td>
                        <Td>{i.entity_type ? nameOf(i.entity_type) : "—"}</Td>
                        <Td>{SOURCES.includes(i.source) ? t(`audit.source.${i.source}`) : i.source}</Td>
                        <Td>
                          <Button
                            variant="ghost"
                            aria-expanded={expanded}
                            aria-label={t(expanded ? "audit.hide_aria" : "audit.show_aria", { action: actionName(i.action), time })}
                            onClick={() => setOpen(expanded ? null : i.id)}
                          >
                            {t(expanded ? "audit.hide" : "audit.show")}
                          </Button>
                        </Td>
                      </tr>
                      {expanded ? (
                        <tr>
                          <Td colSpan={6}>
                            {/* Menempel di kiri & selebar layar: tetap terbaca saat tabel digulir ke samping di ponsel. */}
                            <div className="sticky left-0 w-fit max-w-[calc(100vw-4rem)]">{details(i)}</div>
                          </Td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </Table>
          )}
          {next && items !== null ? (
            // Galat halaman berikutnya tampil di sini; tombolnya sama (tidak dilepas/disabled) agar fokus bertahan.
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {state === "error" ? (
                <span role="alert" className="text-danger">
                  {t("audit.error")}
                </span>
              ) : null}
              <Button variant="secondary" aria-disabled={busy || undefined} onClick={() => (busy ? undefined : void load(next))}>
                {t(state === "error" ? "audit.retry" : "audit.load_more")}
              </Button>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
