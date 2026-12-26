import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import type { TenantPlan } from "./api";
import { clearPlanSignal, notePlanDenial } from "./planSignal";

const PLAN = "GET /api/v1/tenant/plan";
const MENU = "GET /api/v1/modules/menu";
const T1 = "aaaaaaaa-0000-4000-8000-000000000001";
const T2 = "aaaaaaaa-0000-4000-8000-000000000002";
const jwt = (tid: string) => `h.${btoa(JSON.stringify({ tid }))}.s`;
const tenant = (tenant_id: string, name: string) => ({ tenant_id, name, slug: name.toLowerCase() });

const PLAN_MENU = [{ key: "plans.usage", label: "menu.plans.usage", module: "plans", icon: "gear", order: 1, route: "/settings/plan", children: [] }];
const plan = (o: Partial<TenantPlan>): TenantPlan => ({
  plan_code: "trial",
  status: "trial",
  trial_ends_at: null,
  limits: { max_users: 5, max_companies: 1, max_branches: 2, max_warehouses: 2, attachment_bytes: 1, audit_retention_days: 90, import_max_rows: 1, modules: [] },
  usage: { users: 1, companies: 1, branches: 0, warehouses: 0, attachment_bytes: 0 },
  ...o,
});
const inDays = (n: number) => new Date(Date.now() + n * 86_400_000 - 60_000).toISOString();

function setup(handlers: Record<string, (r: Request) => Response>, path = "/", tid = T1) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, { ...TOKEN, access_token: jwt(tid) }),
    "GET /api/v1/auth/tenants": () => jsonResponse(200, [tenant(T1, "Satu"), tenant(T2, "Dua")]),
    [MENU]: () => jsonResponse(200, PLAN_MENU),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  render(<App />);
  return f;
}
const banner = () => screen.findByTestId("plan-banner");
const planCalls = (f: ReturnType<typeof mockApi>) => f.calls.filter((c) => c.key === PLAN).length;
const denied = (method: string, tid: string, code = "plan.read_only") =>
  notePlanDenial(new Request("http://x/api/v1/x", { method, headers: { Authorization: `Bearer ${jwt(tid)}` } }), problem(403, code));

beforeEach(() => {
  localStorage.clear();
  clearPlanSignal();
});
afterEach(() => vi.unstubAllGlobals());

describe("Banner paket di shell", () => {
  it("trial <= 7 hari: sisa hari + tautan ke halaman paket, lolos axe", async () => {
    setup({ [PLAN]: () => jsonResponse(200, plan({ trial_ends_at: inDays(3) })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Masa trial tersisa 3 hari."));
    expect(within(b).getByRole("link", { name: "Lihat paket" })).toHaveAttribute("href", "/settings/plan");
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it.each([
    ["trial masih lama", plan({ trial_ends_at: inDays(20) })],
    ["aktif", plan({ plan_code: "business", status: "active" })],
  ])("%s: tanpa banner", async (_n, p) => {
    const f = setup({ [PLAN]: () => jsonResponse(200, p) });
    const b = await banner();
    await waitFor(() => expect(planCalls(f)).toBe(1));
    await Promise.resolve();
    expect(b).toBeEmptyDOMElement();
  });

  it.each([
    ["read_only", "Data hanya dapat dibaca karena langganan tidak aktif."],
    ["archived", "Tenant diarsipkan."],
    ["purge_pending", "Tenant menunggu penghapusan."],
  ] as const)("status %s dari paket", async (status, text) => {
    setup({ [PLAN]: () => jsonResponse(200, plan({ status })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent(text));
  });

  it("tanpa izin paket: tidak meminta paket; penolakan tulis memunculkan banner tanpa tautan", async () => {
    const f = setup({ [MENU]: () => jsonResponse(200, []) });
    const b = await banner();
    await waitFor(() => expect(f.calls.some((c) => c.key === MENU)).toBe(true));
    expect(b).toBeEmptyDOMElement();
    await denied("POST", T1, "permission.denied");
    expect(b).toBeEmptyDOMElement();
    await denied("POST", T1);
    await waitFor(() => expect(b).toHaveTextContent("Data hanya dapat dibaca"));
    expect(within(b).queryByRole("link")).not.toBeInTheDocument();
    expect(planCalls(f)).toBe(0);
  });

  it("tenant diarsipkan: menu ditolak → paket dicoba; pemegang izin mendapat tautan", async () => {
    setup({ [MENU]: () => problem(403, "plan.read_only"), [PLAN]: () => jsonResponse(200, plan({ status: "archived" })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Tenant diarsipkan."));
    expect(within(b).getByRole("link", { name: "Lihat paket" })).toBeInTheDocument();
  });

  it("tenant diarsipkan tanpa izin paket: pesan umum tanpa tautan", async () => {
    setup({ [MENU]: () => problem(403, "plan.read_only"), [PLAN]: () => problem(403, "permission.denied") });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Tenant tidak aktif"));
    expect(within(b).queryByRole("link")).not.toBeInTheDocument();
  });

  it("penolakan milik tenant lain diabaikan", async () => {
    setup({ [MENU]: () => jsonResponse(200, []) });
    const b = await banner();
    await denied("POST", T2);
    expect(b).toBeEmptyDOMElement();
  });

  it("paket sudah pulih: penolakan memicu muat ulang lalu banner hilang", async () => {
    let status: TenantPlan["status"] = "read_only";
    const f = setup({ [PLAN]: () => jsonResponse(200, plan({ plan_code: "business", status })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Data hanya dapat dibaca"));
    status = "active";
    await denied("POST", T1);
    await waitFor(() => expect(b).toBeEmptyDOMElement());
    expect(planCalls(f)).toBeLessThanOrEqual(3); // tidak berulang tanpa henti
  });

  it("halaman paket memakai pemberitahuannya sendiri", async () => {
    setup({ [PLAN]: () => jsonResponse(200, plan({ status: "read_only" })) }, "/settings/plan");
    expect(await screen.findByRole("note")).toHaveTextContent("Data hanya dapat dibaca");
    expect(screen.queryByTestId("plan-banner")).not.toBeInTheDocument();
  });
});

describe("Galat paket di form", () => {
  const company = { id: "bbbbbbbb-0000-4000-8000-000000000001", code: "A", legal_name: "PT A", display_name: null, version: 1 };
  const page = { items: [company], page: 1, page_size: 50, has_more: false };
  const submit = async (res: () => Response) => {
    setup({ "GET /api/v1/org/companies": () => jsonResponse(200, page), "POST /api/v1/org/companies": res, [PLAN]: () => jsonResponse(200, plan({ plan_code: "business", status: "active" })) }, "/org/companies");
    // Tunggu company aktif terpilih (isi halaman di-mount ulang) sebelum mengisi form.
    await screen.findByRole("button", { name: "Ubah PT A" });
    await waitFor(() => expect(localStorage.getItem(`erp.activeCompany.${T1}`)).toBe(company.id));
    await screen.findByRole("button", { name: "Ubah PT A" });
    fireEvent.change(await screen.findByLabelText("Kode"), { target: { value: "B" } });
    fireEvent.change(screen.getByLabelText("Nama legal", { selector: "#co-form-legal_name" }), { target: { value: "PT B" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
  };

  it("409 plan.limit_exceeded menyebut sumber daya, pemakaian, dan batas", async () => {
    await submit(() => jsonResponse(409, { code: "plan.limit_exceeded", details: { key: "max_companies", limit: 1, current: 1 } }, "application/problem+json"));
    expect(await screen.findByText(/Batas paket untuk Company tercapai: 1 dari 1 terpakai/)).toBeInTheDocument();
  });

  it("409 tanpa details yang dikenal → pesan umum", async () => {
    await submit(() => jsonResponse(409, { code: "plan.limit_exceeded", details: { key: "toString", limit: 1, current: 1 } }, "application/problem+json"));
    expect(await screen.findByText(/Batas paket tercapai — upgrade paket/)).toBeInTheDocument();
  });

  it("403 plan.read_only bukan pesan akses ditolak", async () => {
    await submit(() => problem(403, "plan.read_only"));
    expect(await screen.findByText(/Langganan tidak aktif sehingga data hanya dapat dibaca/)).toBeInTheDocument();
  });
});
