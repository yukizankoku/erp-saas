import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { createIamApi } from "../iam/api";
import type { MemberListItem, Role } from "../iam/api";
import type { LookupItem, LookupSource } from "../records/meta";
import type { LevelRead } from "./flowsApi";

const PAGE = 200;
const shortId = (id: string) => id.slice(0, 8);

/**
 * Peran dan anggota untuk memilih serta menampilkan approver (#281). Dibaca lewat endpoint IAM dengan izin
 * dan cakupannya sendiri (ADR 0008). `null` = belum dimuat, 403, atau gagal → isian kembali ke UUID dan
 * nama kembali ke awalan UUID.
 */
export interface ApproverChoices {
  roles: LookupItem[] | null;
  /** Mencari anggota aktif di server. */
  members: LookupSource | null;
  /** Nama role/anggota, atau awalan ID dengan penanda bila tidak ada dalam jangkauan pengguna. */
  nameOf: (type: "role" | "user", id: string) => string;
}

const ApproversContext = createContext<ApproverChoices>({ roles: null, members: null, nameOf: (_, id) => shortId(id) });

export const useApproverChoices = (): ApproverChoices => useContext(ApproversContext);

export function ApproverChoicesProvider({ children }: { children: ReactNode }) {
  const { api: client } = useAuth();
  const { t } = useI18n();
  const iam = useMemo(() => createIamApi(client), [client]);
  const [roles, setRoles] = useState<Role[] | null>(null);
  const [known, setKnown] = useState<{ items: MemberListItem[]; complete: boolean } | null>(null);

  useEffect(() => {
    let live = true;
    iam.allRoles().then(
      (items) => live && setRoles(items),
      () => live && setRoles(null),
    );
    iam.members(1, PAGE, { q: "", status: "" }).then(
      (page) => live && setKnown({ items: page.items, complete: !page.has_more }),
      () => live && setKnown(null),
    );
    return () => {
      live = false;
    };
  }, [iam]);

  const label = useCallback(
    (m: MemberListItem) => (m.status === "active" ? m.full_name : t("approval_flows.approver.inactive", { name: m.full_name })),
    [t],
  );
  const members = useMemo(
    (): LookupSource => ({
      search: async (q) => (await iam.members(1, 20, { q, status: "active" })).items.map((m) => ({ id: m.id, label: `${m.full_name} (${m.email})` })),
    }),
    [iam],
  );
  const value = useMemo((): ApproverChoices => {
    const roleNames = new Map(roles?.map((r) => [r.id, r.name]));
    const memberNames = new Map(known?.items.map((m) => [m.id, label(m)]));
    return {
      roles: roles && roles.map((r) => ({ id: r.id, label: r.name })),
      members: known && members,
      nameOf: (type, id) => {
        const name = (type === "role" ? roleNames : memberNames).get(id);
        if (name) return name;
        // Penanda hanya bila daftarnya lengkap; selain itu ID saja, agar tidak keliru menyebut "tidak tersedia".
        const complete = type === "role" ? roles !== null : known?.complete === true;
        return complete ? t("approval_flows.approver.unavailable", { id: shortId(id) }) : shortId(id);
      },
    };
  }, [roles, known, members, label, t]);

  return <ApproversContext.Provider value={value}>{children}</ApproversContext.Provider>;
}

/** Nilai kolom approver pada tabel jenjang. */
export function approverLabel(l: LevelRead, nameOf: ApproverChoices["nameOf"]): string {
  if (l.approver_type === "position") return l.approver_ref ?? "—";
  if (l.approver_type === "user" && l.approver_membership_id) return nameOf("user", l.approver_membership_id);
  if (l.approver_type === "role" && l.approver_role_id) return nameOf("role", l.approver_role_id);
  return "—";
}
