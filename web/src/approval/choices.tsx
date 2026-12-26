import { createContext, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useCompany } from "../company/CompanyContext";
import { createBranchApi, listAllBranches } from "../org/api";
import type { Branch } from "../org/api";

export interface Choice {
  /** UUID huruf kecil (pembanding tanpa peka huruf). */
  id: string;
  label: string;
}

/**
 * Pilihan nilai field kondisi ber-UUID (#190): company yang terlihat user dan cabang company aktif.
 * Kosong (belum dimuat, 403, gagal) → editor kembali ke isian UUID dan kalimat ke awalan UUID.
 */
export interface ConditionChoices {
  company_id: Choice[];
  branch_id: Choice[];
  /** UUID huruf kecil → nama, untuk kalimat kondisi. */
  names: Readonly<Record<string, string>>;
}

const EMPTY: ConditionChoices = { company_id: [], branch_id: [], names: {} };
const ChoicesContext = createContext<ConditionChoices>(EMPTY);

export const useConditionChoices = (): ConditionChoices => useContext(ChoicesContext);

export function ConditionChoicesProvider({ children }: { children: ReactNode }) {
  const { api: client } = useAuth();
  const { companies, companyId } = useCompany();
  const [branches, setBranches] = useState<{ companyId: string; items: Branch[] } | null>(null);

  useEffect(() => {
    if (!companyId) return;
    let alive = true;
    // Tanpa izin lihat cabang (403) pilihan cabang kosong → isian UUID biasa.
    listAllBranches(createBranchApi(client), companyId).then(
      (items) => alive && setBranches({ companyId, items }),
      () => alive && setBranches({ companyId, items: [] }),
    );
    return () => {
      alive = false;
    };
  }, [client, companyId]);

  const value = useMemo((): ConditionChoices => {
    const branchRows = branches && branches.companyId === companyId ? branches.items : [];
    const names: Record<string, string> = {};
    const company_id = companies.map((c) => {
      names[c.id.toLowerCase()] = c.legal_name;
      return { id: c.id.toLowerCase(), label: `${c.code} — ${c.legal_name}` };
    });
    const branch_id = branchRows.map((b) => {
      names[b.id.toLowerCase()] = b.name;
      return { id: b.id.toLowerCase(), label: `${b.code} — ${b.name}` };
    });
    return { company_id, branch_id, names };
  }, [companies, branches, companyId]);

  return <ChoicesContext.Provider value={value}>{children}</ChoicesContext.Provider>;
}
