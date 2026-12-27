import { useCallback, useEffect, useMemo, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { createApiMetaSource } from "./api";
import type { ModelMeta } from "./meta";

/** Metadata model untuk company aktif. Respons milik company/tenant sebelumnya diabaikan. */
export function useModelMeta(modelKey: string, companyId: string) {
  const { api, activeTenantId } = useAuth();
  const source = useMemo(() => createApiMetaSource(api), [api]);
  const [attempt, setAttempt] = useState(0);
  const scope = `${activeTenantId}|${companyId}|${modelKey}|${attempt}`;
  const [result, setResult] = useState<{ scope: string; meta: ModelMeta | null; error: unknown } | null>(null);

  useEffect(() => {
    let live = true;
    source.get(modelKey, { tenantId: activeTenantId, companyId }).then(
      (meta) => live && setResult({ scope, meta, error: null }),
      (error: unknown) => live && setResult({ scope, meta: null, error }),
    );
    return () => {
      live = false;
    };
  }, [source, modelKey, activeTenantId, companyId, scope]);

  const current = result?.scope === scope ? result : null;
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { meta: current?.meta ?? null, error: current?.error ?? null, retry };
}
