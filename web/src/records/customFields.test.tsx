import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import { BRANCH_META_PATH, COMPANY_META_PATH, WAREHOUSE_META_PATH, branchMeta, companyMeta, warehouseMeta } from "../org/metaFixtures";
import { customChange, flattenCustom, fromLocalInput, nestCustom, toLocalInput } from "./custom";
import { validateField } from "./FormView";
import { formatValue } from "./format";
import { rebase } from "./meta";
import type { FieldMeta } from "./meta";
import { parseModelMeta } from "./parseMeta";

const C1 = "0192a000-0000-7000-8000-000000000001";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const W1 = "0192a000-0000-7000-8000-0000000000a1";
const WHP = "/api/v1/org/warehouses";
const BR = "/api/v1/org/branches";

const cf = (key: string, type: string, extra: Record<string, unknown> = {}) => ({
  key: `cf.${key}`, label: { id: `Isian ${key}`, en: key }, type, custom: true, required: false, readOnly: false,
  listDefault: false, searchable: false, sortable: false, filterable: false, groupable: false, ...extra,
});
const OPTIONS = [{ value: "a", label: { id: "Satu", en: "One" } }, { value: "b", label: { id: "Dua", en: "Two" } }];
const FIELDS = [
  cf("rak", "number", { scale: 0, required: true, filterable: true, filterOps: ["eq", "in"] }),
  cf("luas", "number", { scale: 2 }),
  cf("sewa", "money", { scale: 2, currency: "IDR", defaultValue: { amount: "100.00", currency: "IDR" } }),
  cf("tag", "select", { multiple: true, options: OPTIONS, filterable: true, filterOps: ["contains"] }),
  cf("cek", "datetime", { filterable: true, filterOps: ["eq", "in"] }),
  cf("dingin", "boolean"),
  cf("induk", "reference", { ref: { model: "org.branch", labelField: "name" }, filterable: true, filterOps: ["eq", "in"], listDefault: true }),
  cf("kunci", "text", { readOnly: true, maxLength: 20 }),
];
const WH = {
  id: W1, version: 3, company_id: C1, code: "WH1", name: "Gudang Utama", branch_id: null,
  custom_fields: { rak: 5, luas: "12.50", tag: ["a"], cek: "2026-12-01T03:00:00Z", induk: B1, kunci: "tetap" },
};
const BRANCH = { id: B1, version: 1, company_id: C1, code: "JKT", name: "Jakarta" };
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length, total_exact: true });

function setup(record: Record<string, unknown> = WH, handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}) {
  const meta = warehouseMeta();
  meta.fields = [...meta.fields, ...FIELDS] as typeof meta.fields;
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()),
    [BRANCH_META_PATH]: () => jsonResponse(200, branchMeta()),
    [WAREHOUSE_META_PATH]: () => jsonResponse(200, meta),
    "GET /api/v1/org/companies": () => page([{ id: C1, version: 1, code: "C1", legal_name: "PT Alfa", timezone: "Asia/Jakarta" }]),
    [`GET ${BR}`]: () => page([BRANCH]),
    [`GET ${BR}/${B1}`]: () => jsonResponse(200, BRANCH),
    [`GET ${WHP}`]: () => page([record]),
    [`GET ${WHP}/${W1}`]: () => jsonResponse(200, record),
    [`PATCH ${WHP}/${W1}`]: () => jsonResponse(200, record),
    [`POST ${WHP}`]: () => jsonResponse(201, record),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  localStorage.setItem("erp.timeZone", "Asia/Jakarta");
  window.history.pushState(null, "", "/org/warehouses");
  render(<App />);
  const sent = (method: string) => f.calls.filter((c) => c.key.startsWith(`${method} ${WHP}`)).map((c) => c.body);
  return { f, sent };
}
const form = () => screen.getByRole("region", { name: /gudang$/ });
const field = (label: string | RegExp) => within(form()).getByLabelText(label);
const type = (label: string | RegExp, value: string) => fireEvent.change(field(label), { target: { value } });
const save = () => fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
async function edit() {
  fireEvent.click(await screen.findByRole("button", { name: "Ubah WH1" }));
  await screen.findByDisplayValue("Gudang Utama");
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Form field kustom", () => {
  it("menampilkan semua tipe dan hanya mengirim yang diubah, dalam bentuk nilai API", async () => {
    const { sent } = setup();
    await edit();
    expect(field(/^Isian rak/)).toHaveValue("5");
    expect(field("Isian cek")).toHaveValue("2026-12-01T10:00");
    expect(field("Satu")).toBeChecked();
    expect(field("Isian kunci")).toBeDisabled();
    await waitFor(() => expect(field("Isian induk")).toHaveValue("JKT — Jakarta"));
    expect(await seriousViolations(document.body)).toEqual([]);
    type(/^Isian rak/, "7");
    type("Isian luas", "");
    type("Isian sewa", "1500.5");
    type("Isian cek", "2026-12-02T08:30");
    fireEvent.click(field("Dua"));
    fireEvent.click(field("Isian dingin"));
    save();
    await screen.findByText("Gudang disimpan.");
    expect(sent("PATCH")).toEqual([{
      custom_fields: { rak: 7, luas: null, sewa: { amount: "1500.5", currency: "IDR" }, tag: ["a", "b"], cek: "2026-12-02T01:30:00Z", dingin: true },
    }]);
  });

  it("record baru: nilai default terisi; default yang dikosongkan dikirim null; wajib & bulat dicek", async () => {
    const { sent } = setup();
    await screen.findByRole("cell", { name: "Gudang Utama" });
    expect(field("Isian sewa")).toHaveValue("100,00");
    type(/^Kode gudang/, "N");
    type(/^Nama gudang/, "Baru");
    save();
    expect(await screen.findByText("Wajib diisi.")).toBeInTheDocument();
    type(/^Isian rak/, "1.5");
    expect(screen.getByText("Masukkan bilangan bulat, tanpa koma.")).toBeInTheDocument();
    type(/^Isian rak/, "2");
    type("Isian sewa", "");
    save();
    await screen.findByText("Gudang disimpan.");
    expect(sent("POST")).toEqual([{ company_id: C1, code: "N", name: "Baru", custom_fields: { rak: 2, sewa: null } }]);
  });

  it("relasi yang tak boleh dilihat diberi keterangan dan tidak ikut terhapus", async () => {
    const { sent } = setup({ ...WH, custom_fields: { ...WH.custom_fields, induk: null } });
    await edit();
    expect(field("Isian induk")).toHaveAccessibleDescription("Sudah terisi dengan data yang tidak dapat Anda lihat.");
    type(/^Nama gudang/, "X");
    save();
    await screen.findByText("Gudang disimpan.");
    expect(sent("PATCH")).toEqual([{ name: "X" }]);
  });

  it("galat per field memakai pesan server", async () => {
    setup(WH, {
      [`PATCH ${WHP}/${W1}`]: () => jsonResponse(422, {
        code: "custom_field.invalid", title: "x", errors: [{ loc: ["custom_fields", "luas"], code: "max", msg: "Nilai terlalu besar." }],
      }, "application/problem+json"),
    });
    await edit();
    type("Isian luas", "999");
    save();
    expect(await screen.findByText("Nilai terlalu besar.")).toBeInTheDocument();
    expect(field("Isian luas")).toHaveAttribute("aria-invalid", "true");
  });

  it("aturan modul yang menolak satu isian tampil di isian itu", async () => {
    setup(WH, {
      [`PATCH ${WHP}/${W1}`]: () => jsonResponse(422, {
        code: "record.field_invalid", title: "x", errors: [{ loc: ["body", "name"], code: "record.value_taken", msg: "Nilai ini sudah dipakai." }],
      }, "application/problem+json"),
    });
    await edit();
    type(/^Nama gudang/, "Kembar");
    save();
    expect(await screen.findByText("Nilai ini sudah dipakai.")).toBeInTheDocument();
    expect(field(/^Nama gudang/)).toHaveAttribute("aria-invalid", "true");
  });
});

describe("Daftar field kustom", () => {
  it("label relasi dari model target; filter memakai operator server; datetime tak ditawarkan", async () => {
    const { f } = setup();
    expect(await screen.findByRole("cell", { name: "JKT — Jakarta" })).toBeInTheDocument();
    const list = (label: string) => document.querySelector<HTMLElement>(`[id="org.warehouse-f-cf.${label}"]`);
    expect(list("cek")).toBeNull();
    expect(list("induk")).toHaveAttribute("role", "combobox");
    fireEvent.change(list("tag")!, { target: { value: "b" } });
    fireEvent.change(list("rak")!, { target: { value: "5" } });
    const last = () => decodeURIComponent(f.calls.filter((c) => c.key === `GET ${WHP}`).at(-1)!.search);
    await waitFor(() => expect(last()).toContain("filter[cf.tag][contains]=b"));
    expect(last()).toContain("filter[cf.rak][eq]=5");
  });
});

describe("Konversi nilai", () => {
  const meta = parseModelMeta({ ...warehouseMeta(), fields: FIELDS });
  const by = (key: string) => meta.fields.find((x) => x.key === `cf.${key}`)!;

  it("konflik versi: nilai yang dikosongkan orang lain ikut kosong, bukan ditulis balik", () => {
    const before = flattenCustom({ custom_fields: { rak: 5, luas: "1.00" } }, meta);
    const after = flattenCustom({ custom_fields: { luas: "1.00" } }, meta);
    const mine = rebase({ ...before, "cf.luas": "2" }, before, after);
    expect(mine["cf.rak"]).toBeUndefined();
    expect(customChange(by("rak"), mine["cf.rak"], after)).toBeUndefined();
    expect(customChange(by("luas"), mine["cf.luas"], after)).toEqual({ value: "2" });
    expect(nestCustom({ name: "A", "cf.luas": "2" })).toEqual({ name: "A", custom_fields: { luas: "2" } });
  });

  it("bilangan di luar batas aman tetap string; boolean wajib yang belum terisi dikirim false", () => {
    expect(customChange(by("rak"), "9007199254740993", {})).toEqual({ value: "9007199254740993" });
    expect(customChange({ ...by("dingin"), required: true }, undefined, {})).toEqual({ value: false });
    expect(customChange(by("dingin"), undefined, {})).toBeUndefined();
  });

  it("validasi uang tanpa mata uang tetap dan tanggal yang belum lengkap", () => {
    const free: FieldMeta = { ...by("sewa"), currency: undefined };
    expect(validateField(free, { amount: "10", currency: "" })).toBe("currency");
    expect(validateField(free, { amount: "10", currency: "USD" })).toBeNull();
    expect(validateField(free, { amount: "", currency: "USD" })).toBeNull();
    expect(validateField(by("cek"), "?")).toBe("date");
  });

  it("jam lokal ↔ UTC menurut zona pengguna, termasuk pergantian waktu musim panas", () => {
    for (const [local, tz, utc] of [
      ["2026-12-01T10:00", "Asia/Jakarta", "2026-12-01T03:00:00Z"],
      ["2026-07-01T09:15", "America/New_York", "2026-07-01T13:15:00Z"],
      ["2026-03-08T03:30", "America/New_York", "2026-03-08T07:30:00Z"],
      ["2026-11-01T00:30", "America/New_York", "2026-11-01T04:30:00Z"],
      ["0202-06-01T10:00", "Asia/Jakarta", "0202-06-01T02:52:48Z"],
    ] as const) {
      expect(fromLocalInput(local, tz)).toBe(utc);
      expect(toLocalInput(utc, tz)).toBe(local);
    }
    expect(toLocalInput("rusak", "Asia/Jakarta")).toBe("");
  });

  it("uang panjang tampil tanpa pembulatan float", () => {
    const text = formatValue(by("sewa"), { amount: "12345678901234567890.12", currency: "IDR" }, (k) => k, "id");
    expect(text).toBe("IDR 12.345.678.901.234.567.890,12");
  });
});
