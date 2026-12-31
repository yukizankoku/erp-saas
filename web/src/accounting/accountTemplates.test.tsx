import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { warehouseMeta } from "../org/metaFixtures";

const C1 = "0192a000-0000-7000-8000-000000000001";
const COMPANY = { id: C1, version: 1, code: "C1", legal_name: "PT Alfa", functional_currency: "IDR", timezone: "Asia/Jakarta" };
const API = "/api/v1/accounting/accounts";
const INSTALL = "POST /api/v1/accounting/account-templates";
const PAGE = "/accounting/accounts";
const ROW = { id: "0192a000-0000-7000-8000-0000000000a1", version: 1, company_id: C1, code: "1110", name: "Kas", branch_id: null };
const MENU = [{ key: "accounting.account", label: "menu.accounting.account", module: "accounting", icon: "book", order: 1, route: PAGE, model: "accounting.account", children: [] }];
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length });

function setup({ rows = [] as unknown[], actions = true, install = () => jsonResponse(201, { created: 41 }) } = {}) {
  const state = { rows };
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    "GET /api/v1/org/companies": () => page([COMPANY]),
    "GET /api/v1/meta/models/accounting.account": () =>
      jsonResponse(200, { ...warehouseMeta(actions), key: "accounting.account", endpoints: { base: "/accounting/accounts" } }),
    [`GET ${API}`]: () => page(state.rows),
    [INSTALL]: () => {
      const response = install();
      if (response.ok) state.rows = [ROW];
      return response;
    },
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", PAGE);
  return Object.assign(f, render(<App />));
}

const installButton = { name: "Pasang bagan akun" };

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Pasang bagan akun", () => {
  it("mengisi perusahaan yang belum punya akun, lalu daftar dimuat ulang dan tawarannya hilang", async () => {
    const f = setup();
    const button = await screen.findByRole("button", installButton);
    expect(screen.getByRole("heading", { level: 1, name: "Bagan Akun" })).toBeInTheDocument();
    expect(await seriousViolations(f.container)).toEqual([]);
    fireEvent.change(screen.getByLabelText("Jenis usaha"), { target: { value: "service" } });
    fireEvent.click(button);
    expect(await screen.findByText("41 akun dibuat.")).toBeVisible();
    expect(await screen.findByText("Kas")).toBeInTheDocument();
    expect(screen.queryByRole("button", installButton)).not.toBeInTheDocument();
    expect(f.calls.find((c) => c.key === INSTALL)?.body).toEqual({ company_id: C1, template: "service" });
  });

  it("menampilkan alasan bila perusahaan ternyata sudah punya akun", async () => {
    setup({ install: () => problem(409, "accounting.accounts_exist") });
    fireEvent.click(await screen.findByRole("button", installButton));
    expect(await screen.findByRole("alert")).toHaveTextContent("Perusahaan ini sudah punya akun, jadi template tidak bisa dipasang.");
  });

  it("tidak ditawarkan bila sudah ada akun atau tanpa izin menambah akun", async () => {
    const filled = setup({ rows: [ROW] });
    await screen.findByText("Kas");
    await waitFor(() => expect(filled.calls.filter((c) => c.key === `GET ${API}`)).toHaveLength(2)); // daftar dan pemeriksaan
    expect(screen.queryByRole("button", installButton)).not.toBeInTheDocument();
    filled.unmount();

    const viewer = setup({ actions: false });
    await waitFor(() => expect(viewer.calls.some((c) => c.key === `GET ${API}`)).toBe(true));
    expect(screen.queryByRole("button", installButton)).not.toBeInTheDocument();
  });
});
