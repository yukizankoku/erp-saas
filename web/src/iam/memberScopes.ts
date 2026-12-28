import { useEffect, useRef, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import { createBranchApi, createWarehouseApi, listAllBranches, listAllWarehouses } from "../org/api";
import type { MemberScope } from "./api";

export interface Unit {
  id: string;
  name: string;
}
export interface CompanyUnits {
  branches: Unit[];
  warehouses: Unit[];
  /** Sebagian daftar gagal dimuat (mis. tanpa izin lihat cabang): pilihan tidak lengkap. */
  partial: boolean;
}

export const scopeKey = (s: MemberScope): string => [s.company_id, s.branch_id ?? "", s.warehouse_id ?? ""].join(":");
export const isWholeCompany = (s: MemberScope): boolean => !s.branch_id && !s.warehouse_id;

/** Cabang & gudang tiap company, dimuat sekali per company selama komponen hidup. */
export function useCompanyUnits(companyIds: string[]): Record<string, CompanyUnits> {
  const { api: client } = useAuth();
  const [units, setUnits] = useState<Record<string, CompanyUnits>>({});
  const requested = useRef(new Set<string>());
  const key = [...new Set(companyIds)].sort().join(",");
  useEffect(() => {
    const branches = createBranchApi(client);
    const warehouses = createWarehouseApi(client);
    for (const id of key.split(",")) {
      if (!id || requested.current.has(id)) continue;
      requested.current.add(id);
      void Promise.allSettled([listAllBranches(branches, id), listAllWarehouses(warehouses, id)]).then(([b, w]) =>
        setUnits((prev) => ({
          ...prev,
          [id]: {
            branches: b.status === "fulfilled" ? b.value : [],
            warehouses: w.status === "fulfilled" ? w.value : [],
            partial: b.status === "rejected" || w.status === "rejected",
          },
        })),
      );
    }
  }, [client, key]);
  return units;
}

/** Teks satu baris akses data; unit yang tidak terbaca (dihapus/tanpa izin) memakai awal ID-nya. */
export function useScopeLabel(units: Record<string, CompanyUnits>): (s: MemberScope) => string {
  const { t } = useI18n();
  const { companies } = useCompany();
  const nameOf = (list: Unit[] | undefined, id: string) => list?.find((x) => x.id === id)?.name ?? t("iam.members.unknown_unit", { id: id.slice(0, 8) });
  return (s) => {
    const company = companies.find((c) => c.id === s.company_id)?.legal_name ?? t("iam.members.unknown_unit", { id: s.company_id.slice(0, 8) });
    const known = units[s.company_id];
    if (s.branch_id) return t("iam.members.scope.branch", { company, name: nameOf(known?.branches, s.branch_id) });
    if (s.warehouse_id) return t("iam.members.scope.warehouse", { company, name: nameOf(known?.warehouses, s.warehouse_id) });
    return t("iam.members.scope.company", { company });
  };
}
