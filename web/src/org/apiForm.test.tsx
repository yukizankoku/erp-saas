import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { BRANCH_META_PATH, COMPANY_META_PATH, WAREHOUSE_META_PATH, branchMeta, companyMeta, warehouseMeta } from "./metaFixtures";

const C1 = "0192a000-0000-7000-8000-000000000001";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const W1 = "0192a000-0000-7000-8000-0000000000a1";
const row = { version: 3, company_id: C1, created_at: "2026-12-01T03:00:00Z", updated_at: "2026-12-01T03:00:00Z" };
const COMPANY = { ...row, id: C1, code: "C1", legal_name: "PT Alfa", npwp: null, address: "", logo_key: null, functional_currency: "IDR", timezone: "Asia/Jakarta", default_language: "id", fiscal_year_start_month: 1, settings: {} };
const BRANCH = { ...row, id: B1, code: "JKT", name: "Jakarta", address: "", timezone: null };
const WH = { ...row, id: W1, code: "WH1", name: "Gudang Utama", branch_id: B1 };
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false });
const BR = "/api/v1/org/branches";
const WHP = "/api/v1/org/warehouses";
const CO = "/api/v1/org/companies";

function setup(path: string, handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()),
    [BRANCH_META_PATH]: () => jsonResponse(200, branchMeta()),
    [WAREHOUSE_META_PATH]: () => jsonResponse(200, warehouseMeta()),
    [`GET ${CO}`]: () => page([COMPANY]),
    [`GET ${BR}`]: () => page([BRANCH]),
    [`GET ${BR}/${B1}`]: () => jsonResponse(200, BRANCH),
    [`GET ${WHP}`]: () => page([WH]),
    [`GET ${WHP}/${W1}`]: () => jsonResponse(200, WH),
    ...handlers,
  });
  const ifMatch: (string | null)[] = [];
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
    if (req.method === "PATCH") ifMatch.push(req.headers.get("if-match"));
    return f(input, init);
  });
  window.history.pushState(null, "", path);
  render(<App />);
  return Object.assign(f, { ifMatch });
}

/** PATCH pertama konflik; GET setelahnya mengembalikan versi 4 yang diubah orang lain. */
function conflict(base: string, record: Record<string, unknown>, theirs: Record<string, unknown>) {
  let patches = 0;
  const latest = () => (patches ? { ...record, ...theirs, version: 4 } : record);
  return {
    [`GET ${base}/${String(record.id)}`]: () => jsonResponse(200, latest()),
    [`PATCH ${base}/${String(record.id)}`]: () => (patches++ === 0 ? problem(409, "record.version_conflict") : jsonResponse(200, latest())),
  };
}

const save = () => fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
const type = (label: string | RegExp, value: string, selector = "input") =>
  fireEvent.change(screen.getByLabelText(label, { selector }), { target: { value } });

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Konflik versi saat menyimpan", () => {
  it("cabang: versi terbaru dimuat, pengguna diberi tahu, simpan berikutnya memakai versi baru", async () => {
    const f = setup("/org/branches", conflict(BR, BRANCH, { address: "Jl. Baru" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ubah JKT" }));
    type("Nama cabang", "Punyaku");
    save();
    expect(await screen.findByRole("alert")).toHaveTextContent("Versi terbaru sudah dimuat");
    expect(screen.getByLabelText("Nama cabang")).toHaveValue("Punyaku");
    expect(screen.getByLabelText(/Alamat/, { selector: "#branch-form-address" })).toHaveValue("Jl. Baru");
    save();
    expect(await screen.findByText("Cabang disimpan.")).toBeInTheDocument();
    expect(f.ifMatch).toEqual(['"3"', '"4"']);
  });

  it("gudang (FormView): isian dipertahankan, field lain ikut server, hanya perubahan yang dikirim", async () => {
    const f = setup("/org/warehouses", conflict(WHP, WH, { code: "WH-LAIN" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ubah WH1" }));
    await screen.findByDisplayValue("Gudang Utama");
    type(/^Nama gudang/, "Punyaku");
    save();
    expect(await screen.findByText(/Versi terbaru sudah dimuat/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^Kode gudang/)).toHaveValue("WH-LAIN");
    expect(screen.getByLabelText(/^Nama gudang/)).toHaveValue("Punyaku");
    save();
    expect(await screen.findByText("Gudang disimpan.")).toBeInTheDocument();
    expect(f.ifMatch).toEqual(['"3"', '"4"']);
    expect(f.calls.filter((c) => c.key === `PATCH ${WHP}/${W1}`).map((c) => c.body)).toEqual([{ name: "Punyaku" }, { name: "Punyaku" }]);
  });

  it("company: versi terbaru dimuat dan simpan berikutnya memakai versi baru", async () => {
    const f = setup("/org/companies", conflict(CO, COMPANY, { address: "Jl. Baru" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ubah PT Alfa" }));
    type("Nama legal", "PT Punyaku", "#co-form-legal_name");
    save();
    expect(await screen.findByText(/Versi terbaru sudah dimuat/)).toBeInTheDocument();
    save();
    expect(await screen.findByText("Perusahaan disimpan.")).toBeInTheDocument();
    expect(f.ifMatch).toEqual(["3", "4"]);
  });
});

describe("Tanpa izin ubah", () => {
  it.each([
    ["/org/companies", COMPANY_META_PATH, companyMeta, "PT Alfa"],
    ["/org/branches", BRANCH_META_PATH, branchMeta, "Jakarta"],
    ["/org/warehouses", WAREHOUSE_META_PATH, warehouseMeta, "Gudang Utama"],
  ] as const)("%s: tanpa tombol simpan maupun ubah", async (path, key, meta, cell) => {
    setup(path, { [key]: () => jsonResponse(200, meta(false)) });
    await screen.findByRole("cell", { name: cell });
    expect(screen.queryByRole("button", { name: "Simpan" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Ubah/ })).toBeNull();
  });
});

describe("Lookup cabang di gudang", () => {
  it("mencari dengan q dan page_size=20 tanpa memuat semua cabang; lolos axe", async () => {
    const f = setup("/org/warehouses", { [`POST ${WHP}`]: () => jsonResponse(201, WH) });
    const cb = await screen.findByRole("combobox", { name: "Cabang (opsional)" });
    fireEvent.change(cb, { target: { value: "jak" } });
    await screen.findByRole("option", { name: "JKT — Jakarta" });
    const searches = f.calls.filter((c) => c.key === `GET ${BR}`).map((c) => new URLSearchParams(c.search));
    expect(searches.some((s) => s.get("q") === "jak" && s.get("page_size") === "20")).toBe(true);
    expect(searches.every((s) => s.get("page") === "1")).toBe(true);
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("respons basi dibuang", async () => {
    let release: (r: Response) => void = () => {};
    setup("/org/warehouses", {
      [`GET ${BR}`]: (r) => {
        const q = new URL(r.url).searchParams.get("q");
        if (q === "a") return new Promise<Response>((res) => { release = res; });
        return page(q === "ab" ? [{ ...BRANCH, name: "Baru" }] : [BRANCH]);
      },
    });
    const cb = await screen.findByRole("combobox", { name: "Cabang (opsional)" });
    fireEvent.change(cb, { target: { value: "a" } });
    await new Promise((r) => setTimeout(r, 400));
    fireEvent.change(cb, { target: { value: "ab" } });
    await screen.findByRole("option", { name: "JKT — Baru" });
    release(page([{ ...BRANCH, name: "Basi" }]));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("option", { name: "JKT — Basi" })).toBeNull();
  });

  it("tanpa izin view cabang: read-only dengan label dari baris induk", async () => {
    setup("/org/warehouses", {
      [BRANCH_META_PATH]: () => problem(404, "meta.model_unknown"),
      [`GET ${WHP}/${W1}`]: () => jsonResponse(200, { ...WH, branch_id_label: "Cabang Jakarta" }),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Ubah WH1" }));
    const field = await screen.findByDisplayValue("Cabang Jakarta");
    expect(field).toBeDisabled();
    expect(screen.getByLabelText("Cabang (opsional)")).toBe(field);
    expect(screen.queryByRole("combobox", { name: "Cabang (opsional)" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Filter cabang" })).toBeNull();
  });
});

describe("FormView mode API", () => {
  it("422 dipetakan per field dan hilang saat diubah; maxLength, widget, immutable dari metadata", async () => {
    const meta = warehouseMeta();
    meta.fields = (meta.fields as Record<string, unknown>[]).map((f) =>
      f.key === "code" ? { ...f, immutable: true, maxLength: 32 } : f.key === "name" ? { ...f, widget: "textarea" } : f,
    );
    setup("/org/warehouses", {
      [WAREHOUSE_META_PATH]: () => jsonResponse(200, meta),
      [`PATCH ${WHP}/${W1}`]: () =>
        jsonResponse(422, { code: "request.invalid", title: "x", errors: [{ loc: ["body", "name"], msg: "bad", type: "value_error" }] }, "application/problem+json"),
    });
    const form = () => screen.getByRole("region", { name: "Ubah gudang" });
    await screen.findByRole("cell", { name: "Gudang Utama" });
    expect(screen.getByLabelText(/^Kode gudang/)).toBeEnabled();
    expect(screen.getByLabelText(/^Kode gudang/)).toHaveAttribute("maxlength", "32");
    fireEvent.click(screen.getByRole("button", { name: "Ubah WH1" }));
    await waitFor(() => expect(within(form()).getByLabelText(/^Kode gudang/)).toBeDisabled());
    const name = within(form()).getByLabelText(/^Nama gudang/);
    expect(name.tagName).toBe("TEXTAREA");
    fireEvent.change(name, { target: { value: "X" } });
    save();
    expect(await screen.findByText("Nilai tidak valid.")).toBeInTheDocument();
    expect(name).toHaveAttribute("aria-invalid", "true");
    fireEvent.change(name, { target: { value: "XY" } });
    expect(screen.queryByText("Nilai tidak valid.")).toBeNull();
    expect(localStorage.getItem(`erp.draft.org.warehouse.${W1}`)).toBeNull();
  });
});
