import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import type { TenantPlan } from "./api";

const URL = "GET /api/v1/tenant/plan";
const MENU = "GET /api/v1/modules/menu";
const MiB = 1024 * 1024;

const plan = (o: Partial<TenantPlan> = {}): TenantPlan => ({
  plan_code: "business",
  status: "active",
  trial_ends_at: null,
  limits: {
    max_users: 50,
    max_companies: 5,
    max_branches: 10,
    max_warehouses: 20,
    attachment_bytes: 200 * MiB,
    audit_retention_days: 365,
    import_max_rows: 10000,
    modules: [],
  },
  usage: { users: 3, companies: 4, branches: 10, warehouses: 0, attachment_bytes: 1.5 * MiB },
  ...o,
});

function setup(handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [URL]: () => jsonResponse(200, plan()),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/settings/plan");
  return render(<App />);
}
const serve = (p: TenantPlan) => setup({ [URL]: () => jsonResponse(200, p) });
const row = async (name: string) => (await screen.findByRole("cell", { name })).closest("tr")!;
const value = (term: string) => screen.getByText(term, { selector: "dt" }).nextElementSibling;

beforeEach(() => localStorage.clear());
afterEach(() => vi.useRealTimers());

describe("Halaman paket & pemakaian", () => {
  it("menampilkan paket, status, pemakaian vs batas, dan lolos axe", async () => {
    setup();
    expect(await screen.findByRole("heading", { level: 1, name: "Paket & pemakaian" })).toBeInTheDocument();
    const storage = await row("Penyimpanan lampiran");
    expect(storage).toHaveTextContent("1,5 MB");
    expect(storage).toHaveTextContent("200 MB");
    expect(value("Paket")).toHaveTextContent("Business");
    expect(value("Status")).toHaveTextContent("Aktif");
    expect(value("Retensi audit (hari)")).toHaveTextContent("365");
    expect(value("Maksimum baris import")).toHaveTextContent("10.000");
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
    expect(screen.queryByText("Trial berakhir")).not.toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("menandai >=80% dan >=100% dengan teks", async () => {
    setup();
    expect(within(await row("Company")).getByText("Mendekati batas")).toBeInTheDocument();
    expect(within(await row("Cabang")).getByText("Batas tercapai")).toBeInTheDocument();
    expect(await row("User")).not.toHaveTextContent(/batas/i);
  });

  it("batas null tampil tanpa batas; batas 0 ditandai penuh", async () => {
    const base = plan();
    serve(plan({ limits: { ...base.limits, max_users: null, max_warehouses: 0, import_max_rows: null } }));
    const users = await row("User");
    expect(users).toHaveTextContent("Tanpa batas");
    expect(users).not.toHaveTextContent("tercapai");
    expect(within(await row("Gudang")).getByText("Batas tercapai")).toBeInTheDocument();
    expect(value("Maksimum baris import")).toHaveTextContent("Tanpa batas");
    expect(document.body).not.toHaveTextContent(/NaN|Infinity/);
  });

  it("trial: sisa hari dan tanggal berakhir", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-03-07T12:00:00Z"));
    serve(plan({ plan_code: "trial", status: "trial", trial_ends_at: "2026-03-10T03:00:00Z" }));
    expect(await screen.findByRole("note")).toHaveTextContent("Masa trial tersisa 3 hari.");
    expect(value("Trial berakhir")).toHaveTextContent("10 Maret 2026");
  });

  it.each([
    ["read_only", "Data hanya dapat dibaca karena langganan tidak aktif."],
    ["archived", "Tenant diarsipkan. Data tidak dapat dibuka sampai paket diaktifkan kembali."],
    ["purge_pending", "Tenant menunggu penghapusan. Data tidak dapat dibuka."],
  ] as const)("status %s menampilkan pemberitahuan baca-saja", async (status, text) => {
    serve(plan({ status }));
    expect(await screen.findByRole("note")).toHaveTextContent(text);
    expect(screen.queryByRole("button", { name: /upgrade|bayar/i })).not.toBeInTheDocument();
  });

  it("tenant tanpa paket (fail-closed) ditampilkan jelas", async () => {
    const zero = { max_users: 0, max_companies: 0, max_branches: 0, max_warehouses: 0, attachment_bytes: 0, audit_retention_days: 0, import_max_rows: 0, modules: [] };
    serve(plan({ plan_code: null, status: "read_only", limits: zero }));
    expect(await screen.findByRole("note")).toHaveTextContent("Tenant ini belum memiliki paket");
    expect(value("Paket")).toHaveTextContent("Belum ada paket");
    expect(screen.queryByText("Batas tercapai")).toBeNull();
    expect(await row("Company")).toHaveTextContent("—");
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("memakai format bahasa Inggris", async () => {
    localStorage.setItem("erp.locale", "en");
    serve(plan({ trial_ends_at: "2026-03-10T03:00:00Z" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Plan & usage" })).toBeInTheDocument();
    expect(await row("Attachment storage")).toHaveTextContent("1.5 MB");
    expect(value("Trial ends")).toHaveTextContent("March 10, 2026");
    expect(value("Maximum import rows")).toHaveTextContent("10,000");
  });

  it("403 ditangani", async () => {
    setup({ [URL]: () => problem(403, "permission.denied") });
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat paket.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("error lain bisa dicoba ulang", async () => {
    let n = 0;
    setup({ [URL]: () => (n++ === 0 ? problem(500, "internal") : jsonResponse(200, plan())) });
    fireEvent.click(await screen.findByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("menu hanya tampil bila server mengirimnya (izin core.plan.view)", async () => {
    const node = { key: "plans.usage", label: "menu.plans.usage", module: "plans", icon: "gauge", order: 86, route: "/settings/plan", children: [] };
    const first = setup({ [MENU]: () => jsonResponse(200, [node]) });
    expect((await screen.findAllByRole("link", { name: /Paket & Pemakaian/ })).length).toBeGreaterThan(0);
    first.unmount();

    setup({ [MENU]: () => jsonResponse(200, []), [URL]: () => problem(403, "permission.denied") });
    await screen.findByText("Anda tidak memiliki izin untuk melihat paket.");
    expect(screen.queryByRole("link", { name: /Paket & Pemakaian/ })).not.toBeInTheDocument();
  });
});

describe("Unduh data (tenant arsip, #274)", () => {
  const EXPORTS = "GET /api/v1/meta/exports";
  const sources = (archived = true) =>
    jsonResponse(200, {
      archived,
      items: [
        { key: "org.company", base: "/org/companies" },
        { key: "products.unit", base: "/products/units" },
      ],
    });
  const file = () => new Response("code\nA1\n", { status: 200, headers: { "content-disposition": 'attachment; filename="org-company-20270101.csv"' } });
  const archived = () => jsonResponse(200, plan({ status: "archived" }));
  const readOnly = () => problem(403, "plan.read_only");

  it("mengunduh langsung dari rute ekspor walau menu dan daftar ditolak", async () => {
    const createObjectURL = vi.fn(() => "blob:x");
    vi.stubGlobal("URL", Object.assign(globalThis.URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const seen: string[] = [];
    setup({
      [URL]: archived,
      [MENU]: readOnly,
      [EXPORTS]: () => sources(),
      "GET /api/v1/org/companies/export": (r) => {
        seen.push(new globalThis.URL(r.url).search);
        return file();
      },
    });
    expect(await screen.findByRole("heading", { level: 2, name: "Unduh data" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Unduh Satuan (XLSX)" })).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Unduh Perusahaan (CSV)" }));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(seen).toEqual(["?format=csv"]);
    expect(createObjectURL).toHaveBeenCalled();
    click.mockRestore();
  });

  it("galat unduhan ditampilkan", async () => {
    setup({ [URL]: archived, [EXPORTS]: () => sources(), "GET /api/v1/org/companies/export": () => problem(429, "export.busy") });
    fireEvent.click(await screen.findByRole("button", { name: "Unduh Perusahaan (XLSX)" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Unduh Perusahaan (XLSX)" })).toBeEnabled();
  });

  it("tanpa izin melihat paket tetap bisa mengunduh", async () => {
    setup({ [URL]: () => problem(403, "permission.denied"), [EXPORTS]: () => sources() });
    expect(await screen.findByRole("button", { name: "Unduh Perusahaan (CSV)" })).toBeInTheDocument();
  });

  it("tanpa izin ekspor diberi tahu; daftar gagal bisa dicoba ulang", async () => {
    let n = 0;
    setup({ [URL]: archived, [EXPORTS]: () => (n++ === 0 ? problem(500, "internal") : jsonResponse(200, { archived: true, items: [] })) });
    fireEvent.click(await screen.findByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByText(/tidak memiliki izin ekspor/)).toBeInTheDocument();
  });

  it("daftar ditolak 403 permission.denied bukan galat", async () => {
    let asked = 0;
    setup({ [URL]: archived, [EXPORTS]: () => (asked++, problem(403, "permission.denied")) });
    await screen.findByRole("table");
    await waitFor(() => expect(asked).toBe(1));
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Coba lagi" })).not.toBeInTheDocument();
  });

  it("daftar ditolak 403 plan.read_only tampil sebagai galat", async () => {
    setup({ [URL]: archived, [EXPORTS]: () => problem(403, "plan.read_only") });
    expect(await screen.findByRole("button", { name: "Coba lagi" })).toBeInTheDocument();
  });

  it("tidak tampil pada tenant aktif", async () => {
    let asked = 0;
    setup({ [EXPORTS]: () => (asked++, sources(false)) });
    await screen.findByRole("table");
    expect(screen.queryByRole("heading", { name: "Unduh data" })).not.toBeInTheDocument();
    expect(asked).toBe(0);
  });
});
