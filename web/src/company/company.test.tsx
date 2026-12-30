import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { CHOICES, jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { warehouseMeta } from "../org/metaFixtures";
import { activeCompanyKey, readActiveCompany, shouldSendCompanyHeader, writeActiveCompany } from "./companyStore";

const T1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const T2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const own = (tenant: string, user = TOKEN.user) => activeCompanyKey({ user, activeTenantId: tenant })!;
const C1 = "0192a000-0000-7000-8000-000000000001";
const C2 = "0192a000-0000-7000-8000-000000000002";
const jwt = (tid: string) => `h.${btoa(JSON.stringify({ tid }))}.s`;
const co = (id: string, legal_name: string) => ({ id, legal_name, code: legal_name });
const page = (items: unknown[], has_more = false) => jsonResponse(200, { items, page: 1, page_size: 200, has_more });

function handlers(tid: string, companies: () => Response, extra: Record<string, () => Response> = {}) {
  return {
    "POST /api/v1/auth/refresh": () => jsonResponse(200, { ...TOKEN, access_token: jwt(tid) }),
    "GET /api/v1/auth/tenants": () => jsonResponse(200, [{ tenant_id: tid, name: "PT Satu" }]),
    "GET /api/v1/org/companies": companies,
    ...extra,
  };
}

/** Header yang dikirim per request (mockApi tidak mencatatnya). */
function spy(h: Record<string, () => Response>) {
  const seen: { key: string; company: string | null }[] = [];
  const f = mockApi(h);
  const wrapped = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
    seen.push({ key: `${req.method} ${new URL(req.url).pathname}`, company: req.headers.get("x-company-id") });
    return f(input, init);
  });
  return Object.assign(wrapped as unknown as typeof fetch, { seen });
}

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(() => vi.unstubAllGlobals());

describe("companyStore", () => {
  it("menyimpan per tenant dan menolak nilai bukan UUID", () => {
    writeActiveCompany(own(T1), C1);
    writeActiveCompany(own(T2), C2);
    expect(readActiveCompany(own(T1))).toBe(C1);
    expect(readActiveCompany(own(T2))).toBe(C2);
    localStorage.setItem(own(T1), "bukan-uuid");
    expect(readActiveCompany(own(T1))).toBeNull();
    expect(readActiveCompany(null)).toBeNull();
  });

  it("header tidak dikirim ke endpoint auth maupun daftar company", () => {
    const o = "http://x";
    expect(shouldSendCompanyHeader("http://x/api/v1/auth/refresh", o)).toBe(false);
    expect(shouldSendCompanyHeader("http://x/api/v1/org/companies?page=1", o)).toBe(false);
    expect(shouldSendCompanyHeader("http://x/api/v1/org/companies/choices?page=1", o)).toBe(false);
    expect(shouldSendCompanyHeader("http://x/api/v1/modules", o)).toBe(true);
    expect(shouldSendCompanyHeader("/api/v1/modules", o)).toBe(true);
    expect(shouldSendCompanyHeader("/api/v1/audit/records/branches/x", o)).toBe(false);
    expect(shouldSendCompanyHeader("/api/v1/audit/events?limit=50", o)).toBe(false);
    expect(shouldSendCompanyHeader("/api/v1/approval/inbox?page=1", o)).toBe(false);
    expect(shouldSendCompanyHeader("/api/v1/approval/requests/x/approve", o)).toBe(false);
    expect(shouldSendCompanyHeader("/api/v1/approval/flows", o)).toBe(true);
    expect(shouldSendCompanyHeader("/api/v1/org/companies/", o)).toBe(true);
    expect(shouldSendCompanyHeader("https://evil.example/api/v1/modules", o)).toBe(false);
    expect(shouldSendCompanyHeader("//evil.example/api/v1/modules", o)).toBe(false);
  });
});

describe("pemilih company", () => {
  it("memuat daftar, memilih company pertama, mengirim X-Company-Id, lolos axe", async () => {
    const f = spy(handlers(T1, () => page([co(C1, "PT Alfa"), co(C2, "PT Beta")]), { "GET /api/v1/modules/menu": () => problem(404, "x") }));
    const { container } = render(<App fetchFn={f} />);
    const select = await screen.findByLabelText("Perusahaan");
    expect(select).toHaveValue(C1);
    expect(screen.getByRole("option", { name: "PT Beta" })).toBeInTheDocument();
    await waitFor(() => expect(readActiveCompany(own(T1))).toBe(C1));
    expect(await seriousViolations(container)).toEqual([]);
    expect(f.seen.find((s) => s.key === CHOICES)?.company).toBeNull();
    expect(f.seen.filter((s) => s.key.includes("/auth/")).every((s) => s.company === null)).toBe(true);
  });

  it("pilihan tersimpan dipakai; ganti company menyimpan, menyegarkan menu, dan header berganti", async () => {
    writeActiveCompany(own(T1), C2);
    let menuCalls = 0;
    const f = spy(
      handlers(T1, () => page([co(C1, "PT Alfa"), co(C2, "PT Beta")]), {
        "GET /api/v1/modules/menu": () => {
          menuCalls++;
          return jsonResponse(200, []);
        },
      }),
    );
    render(<App fetchFn={f} />);
    const select = await screen.findByLabelText("Perusahaan");
    expect(select).toHaveValue(C2);
    await waitFor(() => expect(menuCalls).toBeGreaterThan(0));
    const before = menuCalls;
    fireEvent.change(select, { target: { value: C1 } });
    await waitFor(() => expect(menuCalls).toBe(before + 1));
    expect(readActiveCompany(own(T1))).toBe(C1);
    expect(readActiveCompany(own(T2))).toBeNull();
    expect(f.seen.filter((s) => s.key === "GET /api/v1/modules/menu").at(-1)?.company).toBe(C1);
  });

  it("pilihan basi (tidak ada di daftar) direset ke company pertama", async () => {
    writeActiveCompany(own(T1), "0192a000-0000-7000-8000-0000000000ff");
    render(<App fetchFn={mockApi(handlers(T1, () => page([co(C1, "PT Alfa")])))} />);
    expect(await screen.findByLabelText("Perusahaan")).toHaveValue(C1);
    await waitFor(() => expect(readActiveCompany(own(T1))).toBe(C1));
  });

  describe("tautan ?company= (#361)", () => {
    const two = () => page([co(C1, "PT Alfa"), co(C2, "PT Beta")]);

    it("membuka tautan memindahkan company, lalu hilang dari alamat tanpa membuang parameter lain", async () => {
      window.history.replaceState(null, "", `/approvals?id=r1&company=${C2}`);
      writeActiveCompany(own(T1), C1);
      const f = spy(handlers(T1, two, { "GET /api/v1/modules/menu": () => jsonResponse(200, []) }));
      render(<App fetchFn={f} />);
      const select = await screen.findByLabelText("Perusahaan", { selector: "#company-switch" });
      expect(select).toHaveValue(C2);
      await waitFor(() => expect(window.location.search).toBe("?id=r1"));
      expect(readActiveCompany(own(T1))).toBe(C2);
      expect(f.seen.some((s) => s.company === C1)).toBe(false);
      fireEvent.change(select, { target: { value: C1 } });
      await waitFor(() => expect(readActiveCompany(own(T1))).toBe(C1));
      expect(select).toHaveValue(C1);
    });

    it.each(["0192a000-0000-7000-8000-0000000000ff", "bukan-uuid"])("company di luar daftar pengguna diabaikan: %s", async (id) => {
      window.history.replaceState(null, "", `/?company=${id}`);
      writeActiveCompany(own(T1), C2);
      render(<App fetchFn={mockApi(handlers(T1, two))} />);
      expect(await screen.findByLabelText("Perusahaan")).toHaveValue(C2);
      await waitFor(() => expect(readActiveCompany(own(T1))).toBe(C2));
    });
  });

  it("alamat dengan garis miring ganda tidak mematikan aplikasi", async () => {
    window.history.replaceState(null, "", `${window.location.origin}//evil.example/x?company=${C2}`);
    render(<App fetchFn={mockApi(handlers(T1, () => page([co(C1, "PT Alfa"), co(C2, "PT Beta")])))} />);
    expect(await screen.findByLabelText("Perusahaan")).toHaveValue(C2);
    await waitFor(() => expect(window.location.href).toBe(`${window.location.origin}/evil.example/x`));
  });

  it("anggota tanpa izin Perusahaan tetap bisa memilih perusahaan dan membuka modulnya (#351)", async () => {
    window.history.replaceState(null, "", "/demo/items");
    const f = spy(handlers(T1, () => problem(403, "permission.denied"), {
      [CHOICES]: () => page([co(C1, "PT Alfa"), co(C2, "PT Beta")]),
      "GET /api/v1/modules/menu": () => jsonResponse(200, [{ key: "demo.item", label: "menu.org.warehouse", module: "demo", icon: "box", order: 1, route: "/demo/items", model: "demo.item", children: [] }]),
      "GET /api/v1/meta/models/demo.item": () => jsonResponse(200, { ...warehouseMeta(false), key: "demo.item", endpoints: { base: "/demo/items" } }),
      "GET /api/v1/demo/items": () => page([{ id: "w1", version: 1, company_id: C1, code: "WH1", name: "Gudang Utama", branch_id: null }]),
    }));
    render(<App fetchFn={f} />);
    expect(await screen.findByText("Gudang Utama")).toBeInTheDocument();
    expect(screen.queryByText("Pilih perusahaan aktif di bilah atas terlebih dahulu.")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Perusahaan"), { target: { value: C2 } });
    await waitFor(() => expect(f.seen.some((s) => s.key === "GET /api/v1/demo/items" && s.company === C2)).toBe(true));
    expect(f.seen.some((s) => s.key === "GET /api/v1/org/companies")).toBe(false);
  });
  it("403 menyembunyikan pemilih", async () => {
    const f = mockApi(handlers(T1, () => problem(403, "auth.forbidden")));
    render(<App fetchFn={f} />);
    await screen.findByText("PT Satu");
    await waitFor(() => expect(f.calls.some((c) => c.key === CHOICES)).toBe(true));
    expect(screen.queryByLabelText("Perusahaan")).not.toBeInTheDocument();
  });

  it("memuat semua halaman daftar (has_more)", async () => {
    let n = 0;
    const f = mockApi(handlers(T1, () => (n++ === 0 ? page([co(C1, "PT Alfa")], true) : page([co(C2, "PT Beta")]))));
    render(<App fetchFn={f} />);
    await screen.findByRole("option", { name: "PT Beta" });
    expect(n).toBe(2);
  });
});
