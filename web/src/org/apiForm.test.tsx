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
    [`GET ${CO}/${C1}`]: () => jsonResponse(200, COMPANY),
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
    await screen.findByDisplayValue("Jakarta");
    type(/^Nama cabang/, "Punyaku");
    save();
    expect(await screen.findByText(/Versi terbaru sudah dimuat/)).toBeInTheDocument();
    expect(screen.getByLabelText(/^Nama cabang/)).toHaveValue("Punyaku");
    expect(screen.getByLabelText(/^Alamat cabang/)).toHaveValue("Jl. Baru");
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
    await screen.findByDisplayValue("PT Alfa");
    type(/^Nama legal/, "PT Punyaku");
    save();
    expect(await screen.findByText(/Versi terbaru sudah dimuat/)).toBeInTheDocument();
    save();
    expect(await screen.findByText("Perusahaan disimpan.")).toBeInTheDocument();
    expect(f.ifMatch).toEqual(['"3"', '"4"']);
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

/** Respons yang ditahan sampai `release` dipanggil. */
function held() {
  let release: (r: Response) => void = () => {};
  const response = new Promise<Response>((res) => { release = res; });
  return { response, release: (r: Response) => release(r) };
}
const B2 = "0192a000-0000-7000-8000-0000000000b2";
const W2 = "0192a000-0000-7000-8000-0000000000a2";

describe("Regresi QA", () => {
  it("Enter sebelum hasil teks baru tiba tidak memilih apa pun dan tidak men-submit", async () => {
    const pending = held();
    const f = setup("/org/warehouses", {
      [`GET ${BR}`]: (r) => (new URL(r.url).searchParams.get("q") === "377" ? pending.response : page([BRANCH])),
    });
    const cb = await screen.findByRole("combobox", { name: "Cabang (opsional)" });
    fireEvent.keyDown(cb, { key: "ArrowDown" });
    await screen.findByRole("option", { name: "JKT — Jakarta" });
    fireEvent.change(cb, { target: { value: "377" } });
    // `false` = default (submit implisit) dicegah.
    expect(fireEvent.keyDown(cb, { key: "Enter" })).toBe(false);
    expect(cb).toHaveValue("377");
    await waitFor(() => expect(f.calls.some((c) => c.search.includes("q=377"))).toBe(true));
    expect(fireEvent.keyDown(cb, { key: "Enter" })).toBe(false);
    expect(cb).toHaveValue("377");
    pending.release(page([{ ...BRANCH, id: B2, code: "C377", name: "Cabang 377" }]));
    await screen.findByRole("option", { name: "C377 — Cabang 377" });
    fireEvent.keyDown(cb, { key: "Enter" });
    expect(cb).toHaveValue("C377 — Cabang 377");
  });

  it("form gudang hanya berisi cabang, kode, nama (tanpa kolom audit)", async () => {
    const meta = warehouseMeta();
    meta.fields = [
      ...(meta.fields as Record<string, unknown>[]),
      ...["created_at", "updated_at"].map((key) => ({ key, labelKey: `field.org.warehouse.${key}`, type: "datetime", readOnly: true })),
    ];
    setup("/org/warehouses", { [WAREHOUSE_META_PATH]: () => jsonResponse(200, meta) });
    const form = await screen.findByRole("region", { name: "Tambah gudang" });
    await within(form).findByRole("combobox");
    expect(within(form).queryByLabelText("Dibuat")).toBeNull();
    expect(within(form).queryByLabelText("Diubah")).toBeNull();
    expect(form.querySelectorAll("input")).toHaveLength(3);
  });

  it("cabang: muat ulang konflik yang terlambat tidak mengambil alih form baris lain", async () => {
    const other = { ...BRANCH, id: B2, code: "SBY", name: "Surabaya" };
    const pending = held();
    let conflicted = false;
    const f = setup("/org/branches", {
      [`GET ${BR}`]: () => page([BRANCH, other]),
      [`GET ${BR}/${B1}`]: () => (conflicted ? pending.response : jsonResponse(200, BRANCH)),
      [`GET ${BR}/${B2}`]: () => jsonResponse(200, other),
      [`PATCH ${BR}/${B1}`]: () => {
        conflicted = true;
        return problem(409, "record.version_conflict");
      },
      [`PATCH ${BR}/${B2}`]: () => jsonResponse(200, other),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Ubah JKT" }));
    await screen.findByDisplayValue("Jakarta");
    type(/^Nama cabang/, "Punyaku");
    save();
    await waitFor(() => expect(f.calls.filter((c) => c.key === `GET ${BR}/${B1}`)).toHaveLength(2));
    fireEvent.click(screen.getByRole("button", { name: "Ubah SBY" }));
    pending.release(jsonResponse(200, { ...BRANCH, version: 4 }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Simpan" })).toBeEnabled());
    expect(screen.getByLabelText(/^Nama cabang/)).toHaveValue("Surabaya");
    expect(screen.queryByText(/Versi terbaru sudah dimuat/)).toBeNull();
    type(/^Nama cabang/, "Surabaya Baru");
    save();
    await screen.findByText("Cabang disimpan.");
    expect(f.calls.filter((c) => c.key.startsWith("PATCH")).map((c) => c.key)).toEqual([`PATCH ${BR}/${B1}`, `PATCH ${BR}/${B2}`]);
  });

  it("gudang: simpan yang terlambat tidak menutup form baris lain", async () => {
    const other = { ...WH, id: W2, code: "WH2", name: "Gudang Dua" };
    const pending = held();
    const f = setup("/org/warehouses", {
      [`GET ${WHP}`]: () => page([WH, other]),
      [`GET ${WHP}/${W2}`]: () => jsonResponse(200, other),
      [`PATCH ${WHP}/${W1}`]: () => pending.response,
    });
    fireEvent.click(await screen.findByRole("button", { name: "Ubah WH1" }));
    await screen.findByDisplayValue("Gudang Utama");
    type(/^Nama gudang/, "X");
    save();
    await waitFor(() => expect(f.ifMatch).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "Ubah WH2" }));
    await screen.findByDisplayValue("Gudang Dua");
    const lists = () => f.calls.filter((c) => c.key === `GET ${WHP}`).length;
    const before = lists();
    pending.release(jsonResponse(200, WH));
    await waitFor(() => expect(lists()).toBeGreaterThan(before));
    expect(screen.getByLabelText(/^Nama gudang/)).toHaveValue("Gudang Dua");
    expect(screen.queryByText("Gudang disimpan.")).toBeNull();
  });

  it("tanpa label: ujung id yang dipakai; branch_id_label dipakai bila ada", async () => {
    setup("/org/warehouses", {
      [BRANCH_META_PATH]: () => problem(404, "meta.model_unknown"),
      [`GET ${WHP}`]: () => page([WH, { ...WH, id: W2, code: "WH2", branch_id: B2, branch_id_label: "Cabang Bandung" }]),
    });
    expect(await screen.findByRole("cell", { name: "Cabang Bandung" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: B1.slice(-8) })).toBeInTheDocument();
  });

  it("pesan sukses hilang saat submit berikutnya", async () => {
    setup("/org/warehouses", { [`POST ${WHP}`]: () => jsonResponse(201, WH) });
    await screen.findByRole("combobox", { name: "Cabang (opsional)" });
    type(/^Kode gudang/, "A");
    type(/^Nama gudang/, "B");
    save();
    await screen.findByText("Gudang disimpan.");
    save();
    expect(screen.queryByText("Gudang disimpan.")).toBeNull();
  });
});
