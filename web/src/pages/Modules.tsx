import { Badge, Button, Dialog, DialogClose, DialogContent, Table, Td, Th } from "@erp/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useErrorMessage } from "../auth/errors";
import { createModulesApi, isForbidden } from "../enablement/api";
import type { ModuleInfo } from "../enablement/api";
import { useI18n } from "../i18n-context";
import { useMenu } from "../shell/MenuContext";

type Scope = "tenant" | "company";
interface Pending {
  mod: ModuleInfo;
  scope: Scope;
}

/**
 * Registry modul (#8): aktivasi per tenant dan per company aktif. `companyId` = company aktif
 * (web belum punya pemilih company nyata; tanpa itu kolom company tidak tampil). Backend otoritatif
 * atas izin, dependensi, dan modul core.
 */
export default function Modules({ companyId }: { companyId?: string }) {
  const { t } = useI18n();
  const errorMessage = useErrorMessage();
  const { api: client } = useAuth();
  const { refresh } = useMenu();
  const api = useMemo(() => createModulesApi(client), [client]);
  const [items, setItems] = useState<ModuleInfo[] | null>(null);
  const [state, setState] = useState<"ok" | "forbidden" | "error">("ok");
  const [actionError, setActionError] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const res = await api.list(companyId);
      if (mine !== seq.current) return;
      setItems(res);
      setState("ok");
    } catch (e) {
      if (mine !== seq.current) return;
      setState(isForbidden(e) ? "forbidden" : "error");
      setItems((prev) => prev ?? []);
    }
  }, [api, companyId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const nameOf = (m: ModuleInfo): string => t(m.name);
  const showCompany = Boolean(companyId) && (items ?? []).some((m) => m.company_enabled !== null);

  const apply = async (mod: ModuleInfo, scope: Scope, enabled: boolean) => {
    setBusy(true);
    setActionError(null);
    try {
      await api.setEnabled(mod.key, enabled, scope, companyId);
      await load();
      refresh?.();
      setPending(null);
    } catch (e) {
      setActionError(isForbidden(e) ? t("modules.forbidden_write") : errorMessage(e));
      setPending(null);
    } finally {
      setBusy(false);
    }
  };

  const onToggle = (mod: ModuleInfo, scope: Scope, current: boolean) => {
    setActionError(null);
    if (current) setPending({ mod, scope });
    else void apply(mod, scope, true);
  };

  return (
    <div>
      <h1 className="text-xl font-semibold">{t("modules.title")}</h1>
      <p className="text-muted">{t("modules.intro")}</p>

      {actionError ? (
        <p role="alert" className="my-2 text-danger">
          {actionError}
        </p>
      ) : null}
      {state === "error" ? (
        <div role="alert" className="my-2 flex items-center gap-2 text-danger">
          {t("modules.error")}
          <Button variant="secondary" onClick={() => void load()}>
            {t("modules.retry")}
          </Button>
        </div>
      ) : null}
      {state === "forbidden" ? (
        <p role="alert" className="text-danger">
          {t("modules.forbidden")}
        </p>
      ) : items === null ? (
        <p role="status" className="text-muted">
          {t("page.loading")}
        </p>
      ) : items.length === 0 ? (
        state === "error" ? null : <p className="text-muted">{t("modules.empty")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>{t("modules.col.name")}</Th>
              <Th>{t("modules.col.version")}</Th>
              <Th>{t("modules.col.depends")}</Th>
              <Th>{t("modules.col.tenant")}</Th>
              {showCompany ? <Th>{t("modules.col.company")}</Th> : null}
            </tr>
          </thead>
          <tbody>
            {items.map((m) => (
              <tr key={m.key}>
                <Td>
                  {nameOf(m)} {m.core ? <Badge tone="info">{t("modules.core")}</Badge> : null}
                </Td>
                <Td>{m.version}</Td>
                <Td>{m.depends_on.length > 0 ? m.depends_on.join(", ") : t("modules.none")}</Td>
                <Td>
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label={t("modules.toggle.tenant", { name: nameOf(m) })}
                    checked={m.enabled}
                    disabled={m.core || busy}
                    onChange={() => onToggle(m, "tenant", m.enabled)}
                  />
                </Td>
                {showCompany ? (
                  <Td>
                    {m.company_enabled === null ? null : (
                      <input
                        type="checkbox"
                        role="switch"
                        aria-label={t("modules.toggle.company", { name: nameOf(m) })}
                        checked={m.company_enabled}
                        disabled={m.core || busy}
                        onChange={() => onToggle(m, "company", m.company_enabled === true)}
                      />
                    )}
                  </Td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </Table>
      )}

      <Dialog open={pending !== null} onOpenChange={(o) => (o || busy ? undefined : setPending(null))}>
        <DialogContent
          title={t("modules.confirm.title")}
          description={pending ? t(`modules.confirm.${pending.scope}`, { name: nameOf(pending.mod) }) : undefined}
        >
          <div className="flex justify-end gap-2 p-4">
            <DialogClose asChild>
              <Button variant="secondary" disabled={busy}>
                {t("common.cancel")}
              </Button>
            </DialogClose>
            <Button variant="danger" disabled={busy} onClick={() => pending && void apply(pending.mod, pending.scope, false)}>
              {t("modules.confirm.action")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
