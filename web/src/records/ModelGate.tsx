import { ApiError } from "@erp/api-client";
import { Button } from "@erp/ui";
import type { ReactNode } from "react";

import { isForbidden } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { ModelMeta } from "./meta";
import { useModelMeta } from "./useModelMeta";

interface Props {
  modelKey: string;
  companyId: string;
  messages: { error: string; forbidden: string };
  children: (meta: ModelMeta) => ReactNode;
}

/** Menunggu metadata model, dengan pesan tanpa izin dan tombol coba lagi. */
export function ModelGate({ modelKey, companyId, messages, children }: Props) {
  const { t } = useI18n();
  const { meta, error, retry } = useModelMeta(modelKey, companyId);
  if (meta) return children(meta);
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
        {messages.forbidden}
      </p>
    );
  }
  return (
    <div role="alert" className="my-2 flex items-center gap-2 text-danger">
      {messages.error}
      <Button variant="secondary" onClick={retry}>
        {t("org.retry")}
      </Button>
    </div>
  );
}
