import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { components } from "@erp/api-client";
import { ApiError } from "@erp/api-client";

import { useOptionalAuth } from "../auth/AuthProvider";
import { clearMetaCache } from "../records/metaCache";
import { useRouter } from "../router";
import { useMenu } from "../shell/MenuContext";
import { activeCompanyKey, linkedCompany, readActiveCompany, setCurrentCompanyId, withoutLinkedCompany, writeActiveCompany } from "./companyStore";

/** Hanya kode dan nama: terlihat semua anggota tanpa izin Perusahaan (ADR 0008 §13). */
export type Company = components["schemas"]["CompanyChoice"];
export type CompanyStatus = "idle" | "loading" | "ready" | "hidden" | "error";

interface CompanyValue {
  companyId: string | undefined;
  companies: Company[];
  /** `hidden` = ditolak (403) atau endpoint tak ada (404): pemilih disembunyikan. */
  status: CompanyStatus;
  setCompany: (id: string) => void;
  /** Muat ulang daftar company (mis. setelah membuat/mengubah company). */
  reload: () => void;
}

const DEFAULT: CompanyValue = { companyId: undefined, companies: [], status: "idle", setCompany: () => {}, reload: () => {} };
const CompanyContext = createContext<CompanyValue>(DEFAULT);
export const useCompany = (): CompanyValue => useContext(CompanyContext);

const PAGE_SIZE = 200;
const MAX_PAGES = 50;

/**
 * Company aktif untuk tenant aktif. Daftar dari `GET /org/companies/choices`; pilihan tersimpan per pengguna dan tenant,
 * pilihan basi (tak ada di daftar) → company pertama. Ganti company → konteks berubah dan menu disegarkan.
 * Tautan dokumen (`?company=`) memindahkan company aktif bila company itu ada di daftar pengguna.
 * Header `X-Company-Id` dikirim klien API dari `companyStore`.
 */
export function CompanyProvider({ children }: { children: ReactNode }) {
  const auth = useOptionalAuth();
  const { refresh } = useMenu();
  const { path, search, navigate } = useRouter();
  const linked = linkedCompany(search);
  const client = auth?.status === "authenticated" ? auth.api : null;
  const tenantId = auth?.activeTenantId ?? null;
  const storeKey = activeCompanyKey(auth);
  const [result, setResult] = useState<{ key: unknown; status: CompanyStatus; companies: Company[] } | null>(null);
  const [chosen, setChosen] = useState<string | null>(() => readActiveCompany(storeKey));
  const [reloadTick, setReloadTick] = useState(0);
  const refreshRef = useRef(refresh);
  useEffect(() => {
    refreshRef.current = refresh;
  });

  // Daftar milik satu pengguna di satu tenant: pilihannya tidak boleh tertulis ke kunci pengguna lain.
  const key = client ? `${auth?.user?.id}|${tenantId}` : null;
  // Metadata model hanya berlaku untuk satu sesi/tenant: buang saat ganti tenant atau logout.
  useEffect(() => clearMetaCache, [client, tenantId]);
  useEffect(() => {
    if (!client) return;
    let alive = true;
    void (async () => {
      try {
        const all: Company[] = [];
        for (let page = 1; page <= MAX_PAGES; page++) {
          const { data } = await client.GET("/api/v1/org/companies/choices", { params: { query: { page, page_size: PAGE_SIZE } } });
          all.push(...(data?.items ?? []));
          if (!data?.has_more) break;
        }
        if (alive) setResult({ key, status: "ready", companies: all });
      } catch (e) {
        const hidden = e instanceof ApiError && (e.status === 403 || e.status === 404);
        if (alive) setResult({ key, status: hidden ? "hidden" : "error", companies: [] });
      }
    })();
    return () => {
      alive = false;
    };
  }, [client, key, reloadTick]);

  const loaded = result?.key === key ? result : null;
  const status: CompanyStatus = !client ? "idle" : (loaded?.status ?? "loading");
  const companies = useMemo(() => loaded?.companies ?? [], [loaded]);
  const listed = (id: string | null) => companies.find((c) => c.id === id)?.id;
  const target = listed(linked);
  // Selama memuat, pilihan tersimpan dipakai apa adanya; setelah daftar ada, pilihan basi → company pertama.
  const companyId =
    status === "ready" ? (target ?? listed(chosen) ?? companies[0]?.id) : status === "loading" ? (linked ?? chosen ?? undefined) : undefined;

  // Tautan sudah dibaca: simpan pilihannya, lalu buang dari alamat supaya pemilih company tetap berlaku.
  useEffect(() => {
    if (status !== "ready" || linked === null) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (target) setChosen(target);
    navigate(path + withoutLinkedCompany(search), { replace: true });
  }, [status, linked, target, path, search, navigate]);

  // ... dan saat ganti company.
  useEffect(() => clearMetaCache, [companyId]);

  useLayoutEffect(() => {
    setCurrentCompanyId(companyId ?? null);
    return () => setCurrentCompanyId(null);
  }, [companyId]);

  useEffect(() => {
    if (status === "ready") writeActiveCompany(storeKey, companyId ?? null);
  }, [status, storeKey, companyId]);

  // Menu disegarkan hanya saat company benar-benar berganti (bukan saat muat awal).
  const prev = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (prev.current !== undefined && companyId !== prev.current) refreshRef.current?.();
    prev.current = companyId;
  }, [companyId]);

  const setCompany = useCallback((id: string) => setChosen(id), [setChosen]);
  const reload = useCallback(() => setReloadTick((n) => n + 1), [setReloadTick]);
  const value = useMemo(() => ({ companyId, companies, status, setCompany, reload }), [companyId, companies, status, setCompany, reload]);
  return <CompanyContext.Provider value={value}>{children}</CompanyContext.Provider>;
}
