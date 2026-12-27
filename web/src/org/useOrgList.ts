import type { ApiClient } from "@erp/api-client";
import { useMemo } from "react";

import { createApiListDataSource } from "../records/api";
import type { ModelMeta } from "../records/meta";

/** Field sudah disaring server per user; tak ada `readPerm` di metadata API. */
export const allowAll = () => true;

/**
 * Model & sumber data daftar org: `company_id` konstan (company aktif) → disembunyikan; `columns`
 * tampil secara default.
 */
export function useOrgList(client: ApiClient["client"], meta: ModelMeta, companyId: string, columns: string[]) {
  const model = useMemo<ModelMeta>(
    () => ({
      ...meta,
      fields: meta.fields.filter((f) => f.key !== "company_id").map((f) => ({ ...f, listDefault: columns.includes(f.key) || (f.custom === true && f.listDefault === true) })),
    }),
    [meta, columns],
  );
  // Endpoint org menerima `q` mulai 1 karakter (grammar baku 2).
  const dataSource = useMemo(() => createApiListDataSource({ client, meta: model, companyId, minQ: 1 }), [client, model, companyId]);
  return { model, dataSource };
}
