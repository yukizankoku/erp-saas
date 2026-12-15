import type { LookupItem, ModelMeta, Row } from "./meta";

/** Model contoh murni metadata: list & form dibuat generik tanpa UI khusus. */
export const customerModel: ModelMeta = {
  key: "demo_customer",
  labelKey: "demo.customer",
  pluralLabelKey: "demo.customer.plural",
  fields: [
    { key: "code", labelKey: "demo.f.code", type: "text", required: true },
    { key: "name", labelKey: "demo.f.name", type: "text", required: true },
    { key: "city", labelKey: "demo.f.city", type: "text", filterable: true, groupable: true },
    { key: "sales", labelKey: "demo.f.sales", type: "reference", ref: { model: "demo_user", labelField: "sales_name" } },
    {
      key: "kind", labelKey: "demo.f.kind", type: "select", filterable: true,
      options: [
        { value: "retail", labelKey: "demo.kind.retail" },
        { value: "wholesale", labelKey: "demo.kind.wholesale" },
        { value: "corporate", labelKey: "demo.kind.corporate" },
      ],
    },
    { key: "active", labelKey: "demo.f.active", type: "boolean", filterable: true },
    { key: "since", labelKey: "demo.f.since", type: "date", listDefault: false },
    { key: "status", labelKey: "demo.f.status", type: "select", options: [
      { value: "draft", labelKey: "status.draft" }, { value: "pending", labelKey: "status.pending" },
      { value: "approved", labelKey: "status.approved" }, { value: "cancelled", labelKey: "status.cancelled" },
    ] },
    {
      key: "credit_limit", labelKey: "demo.f.credit", type: "money", tab: "demo.tab.finance",
      readPerm: "demo.customer.finance.read", writePerm: "demo.customer.finance.write",
    },
    { key: "tax_id", labelKey: "demo.f.tax", type: "text", tab: "demo.tab.finance", readPerm: "demo.customer.finance.read", writePerm: "demo.customer.finance.write", listDefault: false },
  ],
  workflow: {
    field: "status",
    states: [
      { value: "draft", labelKey: "status.draft", tone: "neutral" },
      { value: "pending", labelKey: "status.pending", tone: "warning" },
      { value: "approved", labelKey: "status.approved", tone: "success" },
      { value: "cancelled", labelKey: "status.cancelled", tone: "danger" },
    ],
    actions: [
      { key: "submit", labelKey: "demo.a.submit", perm: "demo.customer.submit", from: ["draft"], to: "pending" },
      { key: "approve", labelKey: "demo.a.approve", perm: "demo.customer.approve", from: ["pending"], to: "approved" },
      { key: "cancel", labelKey: "demo.a.cancel", perm: "demo.customer.cancel", from: ["draft", "pending", "approved"], to: "cancelled", risky: true },
    ],
  },
};

const CITIES = ["Jakarta", "Bandung", "Surabaya", "Medan", "Semarang", "Makassar", "Denpasar", "Yogyakarta"];
const KINDS = ["retail", "wholesale", "corporate"];
const STATUS = ["draft", "pending", "approved", "approved", "cancelled"];

export const DEMO_USERS: LookupItem[] = ["Andi Pratama", "Budi Santoso", "Citra Dewi", "Dewi Lestari", "Eko Wijaya", "Fitri Handayani", "Gunawan Putra", "Hana Kusuma"]
  .map((label, i) => ({ id: `u${i + 1}`, label }));

/** Data deterministik (tanpa random) agar stabil di test. */
export function generateCustomers(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => ({
    id: String(i + 1),
    code: `C-${String(i + 1).padStart(5, "0")}`,
    name: `Pelanggan ${i + 1}`,
    city: CITIES[i % CITIES.length],
    kind: KINDS[i % KINDS.length],
    sales: DEMO_USERS[i % 5]!.id,
    sales_name: DEMO_USERS[i % 5]!.label,
    active: i % 7 !== 0,
    since: `20${String(15 + (i % 10)).padStart(2, "0")}-0${1 + (i % 9)}-15`,
    status: STATUS[i % STATUS.length],
    credit_limit: String(((i * 7919) % 500) * 1_000_000),
    tax_id: `09.${String(100 + (i % 900))}.${String(i % 1000).padStart(3, "0")}.0-000.000`,
  }));
}

export const DEMO_ROLES: Record<string, string[]> = {
  admin: ["demo.customer.finance.read", "demo.customer.finance.write", "demo.customer.submit", "demo.customer.approve", "demo.customer.cancel"],
  sales: ["demo.customer.submit"],
  viewer: [],
};
