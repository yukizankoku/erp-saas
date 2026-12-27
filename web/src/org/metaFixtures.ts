/** Fixture uji: bentuk respons `GET /meta/models/{key}` backend untuk model org. */
const field = (model: string, key: string, type = "text", extra: Record<string, unknown> = {}) => ({
  key,
  labelKey: `field.${model}.${key}`,
  type,
  required: false,
  readOnly: false,
  listDefault: false,
  searchable: false,
  sortable: false,
  filterable: false,
  groupable: false,
  ...extra,
});
const ref = (target: string) => ({ ref: { model: target, labelField: "name" }, filterable: true, groupable: true, filterOps: ["eq", "ne", "in", "isnull"] });
const meta = (key: string, fields: unknown[], actions: boolean, base: string) => ({
  meta_version: 1,
  key,
  labelKey: `model.${key}`,
  pluralLabelKey: `model.${key}.plural`,
  idKey: "id",
  titleField: "name",
  fields,
  actions: { create: actions, edit: actions, delete: actions, export: false, import: false, print: false },
  endpoints: { base },
});

export const branchMeta = (actions = true) =>
  meta(
    "org.branch",
    [
      field("org.branch", "company_id", "reference", ref("org.company")),
      field("org.branch", "code", "text", { required: true, sortable: true, searchable: true, listDefault: true }),
      field("org.branch", "name", "text", { required: true, searchable: true, listDefault: true }),
      field("org.branch", "address", "text", { widget: "textarea" }),
      field("org.branch", "timezone", "text", { nullable: true, maxLength: 64 }),
    ],
    actions,
    "/org/branches",
  );

export const warehouseMeta = (actions = true) =>
  meta(
    "org.warehouse",
    [
      field("org.warehouse", "company_id", "reference", ref("org.company")),
      field("org.warehouse", "branch_id", "reference", ref("org.branch")),
      field("org.warehouse", "code", "text", { required: true, sortable: true, searchable: true, listDefault: true }),
      field("org.warehouse", "name", "text", { required: true, searchable: true, listDefault: true }),
    ],
    actions,
    "/org/warehouses",
  );

export const companyMeta = (actions = true) =>
  meta(
    "org.company",
    [
      field("org.company", "code", "text", { required: true, sortable: true, searchable: true, listDefault: true }),
      field("org.company", "legal_name", "text", { required: true, sortable: true, searchable: true, listDefault: true }),
      field("org.company", "npwp", "text", { nullable: true, maxLength: 16 }),
      field("org.company", "address", "text", { widget: "textarea" }),
      field("org.company", "functional_currency", "text", { listDefault: true, maxLength: 3, defaultValue: "IDR" }),
      field("org.company", "timezone", "text", { maxLength: 64, defaultValue: "Asia/Jakarta" }),
      field("org.company", "default_language", "select", {
        defaultValue: "id",
        options: ["id", "en"].map((value) => ({ value, labelKey: `enum.org.company.default_language.${value}` })),
      }),
      field("org.company", "fiscal_year_start_month", "number", { defaultValue: 1 }),
    ],
    actions,
    "/org/companies",
  );

export const COMPANY_META_PATH = "GET /api/v1/meta/models/org.company";
export const BRANCH_META_PATH = "GET /api/v1/meta/models/org.branch";
export const WAREHOUSE_META_PATH = "GET /api/v1/meta/models/org.warehouse";
