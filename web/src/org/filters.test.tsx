import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, TOKEN } from "../auth/test-utils";
import { BRANCH_META_PATH, COMPANY_META_PATH, WAREHOUSE_META_PATH, branchMeta, companyMeta, warehouseMeta } from "./metaFixtures";

const C1 = "0192a000-0000-7000-8000-000000000001";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const row = { version: 1, company_id: C1, created_at: "2026-12-01T03:00:00Z", updated_at: "2026-12-01T03:00:00Z" };
const COMPANY = { ...row, id: C1, code: "C1", legal_name: "PT Alfa", npwp: null, address: "", logo_key: null, functional_currency: "IDR", timezone: "Asia/Jakarta", default_language: "id", fiscal_year_start_month: 1, settings: {} };
const BRANCH = { ...row, id: B1, code: "JKT", name: "Jakarta", address: "", timezone: null };
const WH = { ...row, id: "0192a000-0000-7000-8000-0000000000w1", code: "WH1", name: "Gudang Utama", branch_id: B1 };
const page = (items: unknown[], page = 1, hasMore = false, total?: number) => jsonResponse(200, { items, page, page_size: 50, has_more: hasMore, total });
/** Gulir ke halaman data ke-2 (100 baris × 40 px). */
const scrollToPage2 = () => fireEvent.scroll(document.querySelector("table")!.parentElement!, { target: { scrollTop: 40 * 150 } });

/** Handler daftar yang mencatat query string dan membalas kosong bila `q` terisi. */
function setup(path: string, kind: "companies" | "branches" | "warehouses", rows: unknown[], opts: { hasMore?: boolean } = {}) {
  const searches: URLSearchParams[] = [];
  const list = (r: Request) => {
    const sp = new URL(r.url).searchParams;
    searches.push(sp);
    if (sp.get("q") === "zzz") return page([]);
    return page(rows, Number(sp.get("page") ?? 1), opts.hasMore ?? false, opts.hasMore ? 300 : undefined);
  };
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()),
    [BRANCH_META_PATH]: () => jsonResponse(200, branchMeta()),
    [WAREHOUSE_META_PATH]: () => jsonResponse(200, warehouseMeta()),
    "GET /api/v1/org/companies": kind === "companies" ? list : () => page([COMPANY]),
    "GET /api/v1/org/branches": kind === "branches" ? list : () => page([BRANCH]),
    "GET /api/v1/org/warehouses": kind === "warehouses" ? list : () => page([WH]),
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  return searches;
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe.each([
  ["/org/companies", "companies", "Cari perusahaan", "PT Alfa", "Tidak ada perusahaan yang cocok dengan pencarian.", null],
  ["/org/branches", "branches", "Cari cabang", "Jakarta", "Tidak ada cabang yang cocok dengan pencarian.", null],
  ["/org/warehouses", "warehouses", "Cari gudang", "Gudang Utama", "Tidak ada gudang yang cocok dengan filter.", null],
] as const)("Pencarian %s", (path, kind, label, cell, emptyMsg, more) => {
  const rows = { companies: [COMPANY], branches: [BRANCH], warehouses: [WH] }[kind];

  it("mengirim q setelah debounce, tanpa q awal, dan memangkas spasi", async () => {
    const searches = setup(path, kind, rows);
    render(<App />);
    await screen.findByRole("cell", { name: cell });
    const base = searches.length; // company context juga memuat /org/companies
    expect(searches.every((sp) => !sp.has("q"))).toBe(true);
    const box = screen.getByLabelText(label);
    fireEvent.change(box, { target: { value: " a" } });
    fireEvent.change(box, { target: { value: "  alf  " } });
    expect(searches).toHaveLength(base); // belum lewat debounce
    await waitFor(() => expect(searches).toHaveLength(base + 1));
    expect(searches[base]?.get("q")).toBe("alf");
    expect(searches[base]?.get("page")).toBe("1");
  });

  it("input hanya spasi tidak mengirim q", async () => {
    const searches = setup(path, kind, rows);
    render(<App />);
    await screen.findByRole("cell", { name: cell });
    const base = searches.length;
    fireEvent.change(screen.getByLabelText(label), { target: { value: "   " } });
    await new Promise((r) => setTimeout(r, 450));
    expect(searches).toHaveLength(base);
  });

  it("hasil kosong saat difilter menampilkan pesan khusus", async () => {
    setup(path, kind, rows);
    render(<App />);
    await screen.findByRole("cell", { name: cell });
    fireEvent.change(screen.getByLabelText(label), { target: { value: "zzz" } });
    expect(await screen.findByText(emptyMsg)).toBeInTheDocument();
    expect(screen.queryByRole("cell", { name: cell })).toBeNull();
  });

  it("filter berubah mengembalikan ke halaman 1", async () => {
    const searches = setup(path, kind, rows, { hasMore: true });
    render(<App />);
    await screen.findByRole("cell", { name: cell });
    if (more) fireEvent.click(screen.getByRole("button", { name: more }));
    else scrollToPage2();
    await waitFor(() => expect(searches.map((sp) => sp.get("page"))).toContain("2"));
    fireEvent.change(screen.getByLabelText(label), { target: { value: "x" } });
    await waitFor(() => expect(searches.at(-1)?.get("q")).toBe("x"));
    expect(searches.at(-1)?.get("page")).toBe("1");
  });
});

describe("Filter cabang di gudang", () => {
  it("mengirim branch_id, menggabungkannya dengan q, dan kembali ke halaman 1", async () => {
    const searches = setup("/org/warehouses", "warehouses", [WH], { hasMore: true });
    render(<App />);
    await screen.findByRole("cell", { name: "Gudang Utama" });
    const filter = await screen.findByRole("combobox", { name: "Filter cabang" });
    scrollToPage2();
    await waitFor(() => expect(searches.map((sp) => sp.get("page"))).toContain("2"));
    fireEvent.keyDown(filter, { key: "ArrowDown" });
    fireEvent.click(await screen.findByRole("option", { name: "JKT — Jakarta" }));
    await waitFor(() => expect(searches.at(-1)?.get("filter[branch_id][eq]")).toBe(B1));
    expect(searches.at(-1)?.get("page")).toBe("1");
    expect(searches.at(-1)?.has("q")).toBe(false);
    fireEvent.change(screen.getByLabelText("Cari gudang"), { target: { value: "wh" } });
    await waitFor(() => expect(searches.at(-1)?.get("q")).toBe("wh"));
    expect(searches.at(-1)?.get("filter[branch_id][eq]")).toBe(B1);
    expect(searches.at(-1)?.get("company_id")).toBe(C1);
    fireEvent.change(filter, { target: { value: "" } });
    await waitFor(() => expect(searches.at(-1)?.has("filter[branch_id][eq]")).toBe(false));
  });
});
