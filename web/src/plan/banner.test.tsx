import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import { activeCompanyKey, readActiveCompany } from "../company/companyStore";
import type { TenantPlan } from "./api";
import { daysLeft } from "./PlanBanner";
import { clearPlanSignal, notePlanDenial, usePlanSignal } from "./planSignal";
import { COMPANY_META_PATH, companyMeta } from "../org/metaFixtures";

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
const denied = (method: string, tid: string, code = "plan.read_only", path = "/api/v1/x") =>
  notePlanDenial(new Request(`http://x${path}`, { method, headers: { Authorization: `Bearer ${jwt(tid)}` } }), problem(403, code));

beforeEach(() => {
  localStorage.clear();
  clearPlanSignal();
});
afterEach(() => vi.unstubAllGlobals());

describe("Banner paket di shell", () => {
  it("penolakan milik tenant pengundang tidak menandai tenant aktif", async () => {
    setup({ [PLAN]: () => problem(403, "permission.denied") });
    const b = await banner();
    await act(() => denied("POST", T1, undefined, "/api/v1/iam/invitations/accept"));
    expect(b).toBeEmptyDOMElement();
    await act(() => denied("POST", T1)); // pembanding: penolakan biasa menampilkan banner
    await waitFor(() => expect(b).not.toBeEmptyDOMElement());
  });

  it("trial <= 7 hari: sisa hari + tautan ke halaman paket, lolos axe", async () => {
    setup({ [PLAN]: () => jsonResponse(200, plan({ trial_ends_at: inDays(3) })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Masa trial tersisa 3 hari."));
    expect(within(b).getByRole("link", { name: "Lihat paket" })).toHaveAttribute("href", "/settings/plan");
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it.each([
    ["trial 8 hari", plan({ trial_ends_at: inDays(8) })],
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

  it("trial tepat 7 hari dan sudah lewat", async () => {
    setup({ [PLAN]: () => jsonResponse(200, plan({ trial_ends_at: inDays(7) })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Masa trial tersisa 7 hari."));
    expect(b).toHaveAttribute("role", "status");
    expect(daysLeft("2026-01-01T00:00:00Z", Date.parse("2026-01-05T00:00:00Z"))).toBe(0);
  });

  it("menu bersarang dikenali", async () => {
    const nested = [{ key: "settings", label: "menu.settings", module: "core", icon: "gear", order: 1, route: null, children: PLAN_MENU }];
    setup({ [MENU]: () => jsonResponse(200, nested), [PLAN]: () => jsonResponse(200, plan({ status: "read_only" })) });
    const b = await banner();
    await waitFor(() => expect(b).toHaveTextContent("Data hanya dapat dibaca"));
  });

  it("penolakan baca tidak diturunkan oleh penolakan tulis berikutnya", async () => {
    setup({ [MENU]: () => jsonResponse(200, []), [PLAN]: () => problem(403, "permission.denied") });
    const b = await banner();
    await denied("GET", T1);
    await waitFor(() => expect(b).toHaveTextContent("Tenant tidak aktif"));
    await denied("POST", T1);
    expect(b).toHaveTextContent("Tenant tidak aktif");
  });

  it("ganti tenant membuang penolakan lama, juga saat kembali", async () => {
    let next = T2;
    setup({
      [MENU]: () => jsonResponse(200, []),
      "POST /api/v1/auth/switch-tenant": () => jsonResponse(200, { access_token: jwt(next), token_type: "bearer", expires_in: 900 }),
    });
    const text = "Data hanya dapat dibaca";
    await denied("POST", T1);
    await waitFor(async () => expect(await banner()).toHaveTextContent(text));
    for (const to of [T2, T1]) {
      next = to;
      fireEvent.change(screen.getByLabelText("Ganti tenant"), { target: { value: to } });
      await waitFor(() => expect(screen.getByLabelText("Ganti tenant")).toHaveValue(to));
      expect(await banner()).toBeEmptyDOMElement();
    }
  });

  it("logout membuang penolakan", async () => {
    setup({ [MENU]: () => jsonResponse(200, []), "POST /api/v1/auth/logout": () => jsonResponse(204) });
    await denied("POST", T1);
    await waitFor(async () => expect(await banner()).toHaveTextContent("Data hanya dapat dibaca"));
    const { result } = renderHook(() => usePlanSignal(T1));
    expect(result.current).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.click(await screen.findByRole("button", { name: "Keluar" }));
    await waitFor(() => expect(result.current).toBeNull());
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

  it("penolakan tenant lain tidak menimpa sinyal tenant aktif", async () => {
    setup({ [MENU]: () => jsonResponse(200, []) });
    const b = await banner();
    await denied("POST", T1);
    await waitFor(() => expect(b).toHaveTextContent("Data hanya dapat dibaca"));
    await denied("POST", T2);
    expect(b).toHaveTextContent("Data hanya dapat dibaca");
  });

  it("penolakan yang selesai dibaca setelah sesi dibuang diabaikan", async () => {
    setup({ [MENU]: () => jsonResponse(200, []) });
    const b = await banner();
    const late = denied("POST", T1);
    clearPlanSignal();
    await late;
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
    setup({ [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()), "GET /api/v1/org/companies": () => jsonResponse(200, page), "POST /api/v1/org/companies": res, [PLAN]: () => jsonResponse(200, plan({ plan_code: "business", status: "active" })) }, "/org/companies");
    // Tunggu company aktif terpilih (isi halaman di-mount ulang) sebelum mengisi form.
    await screen.findByRole("button", { name: "Ubah PT A" });
    await waitFor(() => expect(readActiveCompany(activeCompanyKey({ user: TOKEN.user, activeTenantId: T1 }))).toBe(company.id));
    await screen.findByRole("button", { name: "Ubah PT A" });
    const form = within(await screen.findByRole("region", { name: "Tambah perusahaan" }));
    fireEvent.change(form.getByLabelText(/^Kode/), { target: { value: "B" } });
    fireEvent.change(form.getByLabelText(/^Nama legal/), { target: { value: "PT B" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
  };

  it.each([
    [{ key: "max_companies", limit: 5, current: 6 }, /Batas paket untuk Company tercapai: 6 dari 5 terpakai/],
    [{ key: "attachment_bytes", limit: 200 * 1024 * 1024, current: 1024 * 1024 }, /Penyimpanan lampiran tercapai: 1 MB dari 200 MB/],
    [{ key: "modules", module: "crm", limit: 1, current: 0 }, /Modul ini tidak termasuk dalam paket/],
  ])("409 plan.limit_exceeded dirinci dari details %j", async (details, text) => {
    await submit(() => jsonResponse(409, { code: "plan.limit_exceeded", details }, "application/problem+json"));
    expect(await screen.findByText(text)).toBeInTheDocument();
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
