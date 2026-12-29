import type { ReactNode } from "react";

import { useAuth } from "../auth/AuthProvider";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import type { ModelMeta } from "../records/meta";
import { ModelGate } from "../records/ModelGate";

export interface OrgListContext {
  meta: ModelMeta;
  companyId: string;
}

interface Props {
  modelKey: string;
  /** Prefiks kunci i18n halaman (`title`, `error`, `forbidden`). */
  i18n: "org.branch" | "org.warehouse";
  children: (ctx: OrgListContext) => ReactNode;
}

/** Judul + prasyarat halaman daftar org: company aktif + metadata model (dengan coba lagi). */
export function OrgListPage(props: Props) {
  const { t } = useI18n();
  const { companyId, status } = useCompany();
  const { activeTenantId } = useAuth();
  return (
    <div>
      {/* Judul di luar status muat agar node-nya stabil. */}
      <h1 className="text-xl font-semibold">{t(`${props.i18n}.title`)}</h1>
      {companyId ? (
        // `key`: ganti tenant/company membuang seluruh state halaman (form, pencarian, filter, data).
        <ModelGate
          key={`${activeTenantId}|${companyId}`}
          modelKey={props.modelKey}
          companyId={companyId}
          messages={{ error: t(`${props.i18n}.error`), forbidden: t(`${props.i18n}.forbidden`) }}
        >
          {(meta) => props.children({ meta, companyId })}
        </ModelGate>
      ) : (
        <p role="status" className="text-muted">
          {status === "loading" ? t("page.loading") : t("org.no_company")}
        </p>
      )}
    </div>
  );
}
