import { Select } from "@erp/ui";
import { useCallback, useMemo, useState } from "react";

import { useI18n } from "../i18n-context";
import { createMemoryDataSource, createMemoryLookupSource } from "../records/datasource";
import { DEMO_ROLES, DEMO_USERS, customerModel, generateCustomers } from "../records/demo";
import { FormView } from "../records/FormView";
import { ListView } from "../records/ListView";
import type { Row } from "../records/meta";

/** Demo CORE-UX-01..03: list & form generik dari metadata, 10.000 baris in-memory. Route: /_records */
export default function Records() {
  const { t } = useI18n();
  const [role, setRole] = useState("admin");
  const [editing, setEditing] = useState<Row | "new" | null>(null);
  const rows = useMemo(() => generateCustomers(10_000), []);
  const ds = useMemo(() => createMemoryDataSource(customerModel, rows, 50), [rows]);
  const lookups = useMemo(() => ({ demo_user: createMemoryLookupSource(DEMO_USERS, 50) }), []);
  const can = useCallback((p: string) => (DEMO_ROLES[role] ?? []).includes(p), [role]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">{t(editing ? customerModel.labelKey : customerModel.pluralLabelKey)}</h1>
        <div className="flex items-center gap-2">
          <label htmlFor="demo-role">{t("demo.role")}</label>
          <Select id="demo-role" className="w-32" value={role} onChange={(e) => setRole(e.target.value)}>
            {Object.keys(DEMO_ROLES).map((r) => <option key={r} value={r}>{t(`demo.role.${r}`)}</option>)}
          </Select>
        </div>
      </div>
      {editing ? (
        <FormView key={role} model={customerModel} can={can} lookups={lookups} initial={editing === "new" ? undefined : editing}
          onSave={() => setEditing(null)} onCancel={() => setEditing(null)} />
      ) : (
        <ListView model={customerModel} dataSource={ds} can={can} onOpen={setEditing} onCreate={() => setEditing("new")}
          bulkActions={() => null} />
      )}
    </div>
  );
}
