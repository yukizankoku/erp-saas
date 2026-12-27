import { ApiError } from "@erp/api-client";
import { Button } from "@erp/ui";
import type { ReactNode } from "react";

import { useAuth } from "../auth/AuthProvider";
import { isForbidden } from "../auth/errors";
import { useCompany } from "../company/CompanyContext";
import { useI18n } from "../i18n-context";
import type { ModelMeta } from "../records/meta";
import { useModelMeta } from "../records/useModelMeta";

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
        <WithMeta key={`${activeTenantId}|${companyId}`} companyId={companyId} {...props} />
      ) : (
        <p role="status" className="text-muted">
          {status === "loading" ? t("page.loading") : t("org.no_company")}
        </p>
      )}
    </div>
  );
}

function WithMeta({ modelKey, i18n, children, companyId }: Props & { companyId: string }) {
  const { t } = useI18n();
  const { meta, error, retry } = useModelMeta(modelKey, companyId);
  if (meta) return children({ meta, companyId });
  if (!error) {
    return (
      <p role="status" className="text-muted">
        {t("page.loading")}
      </p>
    );
  }
  // Tanpa izin `view`, server menjawab 404 `meta.model_unknown`.
  if (isForbidden(error) || (error instanceof ApiError && error.code === "meta.model_unknown")) {
    return (
      <p role="alert" className="text-danger">
        {t(`${i18n}.forbidden`)}
      </p>
    );
  }
  return (
    <div role="alert" className="my-2 flex items-center gap-2 text-danger">
      {t(`${i18n}.error`)}
      <Button variant="secondary" onClick={retry}>
        {t("org.retry")}
      </Button>
    </div>
  );
}
