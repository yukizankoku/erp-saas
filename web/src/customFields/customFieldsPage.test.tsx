import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import type { Definition } from "./api";
import { bodyOf, BLANK, changesOf, keyFrom, mergeValues, optionsOf, validate, valuesOf } from "./definition";

const C1 = "0192a000-0000-7000-8000-000000000001";
const F1 = "0192a000-0000-7000-8000-0000000000f1";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const R2 = "0192a000-0000-7000-8000-0000000000a2";
const API = "/api/v1/fields/definitions";
const FIELD: Definition = {
  id: F1,
  model_key: "contacts.contact",
  field_key: "tier",
  field_type: "choice",
  company_id: null,
  label: { id: "Kelas", en: "Tier" },
  help_text: {},
  required: false,
  default_value: null,
  config: { options: [{ value: "gold", label: { id: "Emas" } }] },
  filterable: true,
  personal: false,
  tab: null,
  section: null,
  sort_order: 0,
  visible_role_ids: null,
  editable_role_ids: null,
  active: true,
  version: 3,
  can_manage: true,
};
const MODELS = {
  items: [
    { key: "contacts.contact", has_company: true },
    { key: "org.company", has_company: false },
  ],
  can_create_shared: true,
  can_create_company: true,
};
const role = (id: string, name: string, grants_all = false) => ({ id, name, description: "", template_key: null, grants_all, permissions: [], updated_at: "2026-12-01T00:00:00Z", version: 1 });
const page = (items: unknown[], has_more = false) => jsonResponse(200, { items, page: 1, page_size: 200, has_more });

function setup(handlers: Parameters<typeof mockApi>[0] = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => page([{ id: C1, code: "C1", legal_name: "PT Alfa" }]),
    "GET /api/v1/iam/roles": () => page([role(R1, "Payroll"), role(R2, "Owner", true)]),
    "GET /api/v1/fields/models": () => jsonResponse(200, MODELS),
    [`GET ${API}`]: () => page([FIELD]),
    [`GET ${API}/${F1}/usage`]: () => jsonResponse(200, { count: 12, capped: false, flows: [] }),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/settings/custom-fields");
  const view = render(<App />);
  const sent = (key: string) => f.calls.filter((c) => c.key === key);
  return { f, view, sent };
}
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const check = (name: string | RegExp) => fireEvent.click(screen.getByRole("checkbox", { name }));
const EDIT = "Ubah Kelas, Semua perusahaan";
const NAME = "Nama field (Bahasa Indonesia)";

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Field kustom: daftar", () => {
  it("menampilkan field per jenis data dan lolos axe; field yang tak boleh diatur hanya lihat", async () => {
    const locked = { ...FIELD, id: R1, field_key: "nik", label: { id: "NIK" }, personal: true, required: true, visible_role_ids: [R1], active: false, can_manage: false, company_id: C1 };
    const { view, sent } = setup({ [`GET ${API}`]: () => page([FIELD, locked]) });
    await screen.findByRole("button", { name: EDIT });
    const row = screen.getByText("NIK").closest("tr") as HTMLElement;
    for (const text of ["C1 — PT Alfa", "Wajib", "Data pribadi", "Dibatasi peran", "Nonaktif", "Hanya lihat"]) expect(within(row).getByText(text)).toBeInTheDocument();
    expect(within(row).queryByRole("button")).not.toBeInTheDocument();
    expect(new URLSearchParams(sent(`GET ${API}`)[0]?.search).get("model_key")).toBe("contacts.contact");
    expect(await seriousViolations(view.container)).toEqual([]);
    type("Jenis data", "org.company");
    await waitFor(() => expect(new URLSearchParams(sent(`GET ${API}`).at(-1)?.search).get("model_key")).toBe("org.company"));
  });

  it("403, tanpa hak tambah, dan gagal muat dengan coba lagi", async () => {
    let s = setup({ "GET /api/v1/fields/models": () => problem(403, "permission.denied") });
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat pengaturan field kustom.")).toBeInTheDocument();
    s.view.unmount();
    s = setup({ "GET /api/v1/fields/models": () => jsonResponse(200, { ...MODELS, can_create_shared: false, can_create_company: false }), [`GET ${API}`]: () => page([]) });
    expect(await screen.findByText("Belum ada field kustom untuk jenis data ini.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Tambah field" })).not.toBeInTheDocument();
    s.view.unmount();
    let n = 0;
    setup({ [`GET ${API}`]: () => (n++ === 0 ? problem(500, "x") : page([FIELD])) });
    fireEvent.click(await screen.findByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByRole("button", { name: EDIT })).toBeInTheDocument();
  });

  it("menghapus setelah menunjukkan jumlah data yang terisi", async () => {
    let gone = false;
    const { sent } = setup({
      [`GET ${API}`]: () => page(gone ? [] : [FIELD]),
      [`DELETE ${API}/${F1}`]: () => ((gone = true), jsonResponse(204)),
    });
    await screen.findByRole("button", { name: EDIT });
    click("Hapus Kelas, Semua perusahaan");
    const dialog = await screen.findByRole("dialog", { name: "Hapus field Kelas?" });
    expect(await within(dialog).findByText("12 data yang bisa Anda lihat sudah mengisi field ini.")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus field" }));
    expect(await screen.findByText("Field Kelas dihapus.")).toBeInTheDocument();
    expect(sent(`DELETE ${API}/${F1}`)[0]?.ifMatch).toBe('"3"');
    expect(await screen.findByText("Belum ada field kustom untuk jenis data ini.")).toBeInTheDocument();
  });
});

describe("Field kustom: form", () => {
  it("membuat field pilihan dengan kode otomatis, batas peran, dan perusahaan", async () => {
    const { view, sent } = setup({ [`POST ${API}`]: () => jsonResponse(201, { ...FIELD, label: { id: "Kelas Pelanggan" } }) });
    await screen.findByRole("button", { name: EDIT });
    click("Tambah field");
    expect(await screen.findByLabelText(NAME)).toHaveFocus();
    click("Simpan");
    expect(screen.getByText("Isi nama field.")).toBeInTheDocument();
    type(NAME, "Kelas Pelanggan");
    expect(screen.getByLabelText("Kode field")).toHaveValue("kelas_pelanggan");
    type("Tipe isian", "choice");
    type("Pilihan 1, Bahasa Indonesia", "Sangat baik");
    click("Tambah pilihan");
    type("Pilihan 2, Bahasa Indonesia", "Baik");
    type("Berlaku untuk", C1);
    check(/Berisi data pribadi/);
    check("Batasi ke peran tertentu");
    expect(screen.getByText("Belum ada peran yang dipilih, jadi hanya Owner.")).toBeInTheDocument();
    check("Payroll");
    expect(screen.queryByRole("checkbox", { name: "Owner" })).not.toBeInTheDocument();
    expect(await seriousViolations(view.container)).toEqual([]);
    click("Simpan");
    expect(await screen.findByText("Field Kelas Pelanggan ditambahkan.")).toBeInTheDocument();
    expect(sent(`POST ${API}`)[0]?.body).toMatchObject({
      model_key: "contacts.contact", field_key: "kelas_pelanggan", field_type: "choice", company_id: C1,
      label: { id: "Kelas Pelanggan" }, personal: true, visible_role_ids: [R1], editable_role_ids: null,
      config: { options: [{ value: "sangat_baik", label: { id: "Sangat baik" } }, { value: "baik", label: { id: "Baik" } }] },
    }); // prettier-ignore
  });

  it("mengirim hanya yang diubah; bentrok versi memuat ulang tanpa membuang isian", async () => {
    let n = 0;
    const fresh = { ...FIELD, version: 4, required: true, label: { id: "Kelas baru" } };
    const { sent } = setup({
      [`PATCH ${API}/${F1}`]: () => (n++ === 0 ? problem(409, "record.version_conflict") : jsonResponse(200, fresh)),
      [`GET ${API}/${F1}`]: () => jsonResponse(200, fresh),
    });
    fireEvent.click(await screen.findByRole("button", { name: EDIT }));
    expect(screen.queryByLabelText("Kode field")).not.toBeInTheDocument();
    click("Simpan");
    expect(screen.getByText("Belum ada yang diubah.")).toBeInTheDocument();
    type("Urutan tampil", "5");
    click("Simpan");
    expect(await screen.findByText("Field ini baru saja diubah orang lain.")).toBeInTheDocument();
    click("Muat versi terbaru");
    await waitFor(() => expect(screen.getByLabelText(NAME)).toHaveValue("Kelas baru"));
    expect(screen.getByLabelText("Urutan tampil")).toHaveValue("5");
    click("Simpan");
    await screen.findByText("Field Kelas baru disimpan.");
    expect(sent(`PATCH ${API}/${F1}`).map((c) => [c.ifMatch, c.body])).toEqual([
      ['"3"', { sort_order: 5 }],
      ['"4"', { sort_order: 5 }],
    ]);
  });

  it("field yang dibatasi tetapi dipakai alur persetujuan diberi peringatan; field terbuka tidak diperiksa", async () => {
    let limited: string[] | null = [R1];
    let usage = () => jsonResponse(200, { count: 0, capped: false, flows: ["Kontak", "Khusus Jakarta"] });
    const { view, sent } = setup({
      [`PATCH ${API}/${F1}`]: () => jsonResponse(200, { ...FIELD, visible_role_ids: limited }),
      [`GET ${API}/${F1}/usage`]: () => usage(),
    });
    const save = async () => {
      fireEvent.click(await screen.findByRole("button", { name: EDIT }));
      type("Urutan tampil", "5");
      click("Simpan");
      expect(await screen.findByText("Field Kelas disimpan.")).toBeInTheDocument();
    };
    await save();
    expect(await screen.findByRole("alert")).toHaveTextContent("Field Kelas dibatasi, tetapi dipakai di syarat alur persetujuan: Kontak, Khusus Jakarta.");
    expect(await seriousViolations(view.container)).toEqual([]);

    usage = () => problem(500, "x");
    await save();
    expect(await screen.findByRole("alert")).toHaveTextContent("pemakaiannya di alur persetujuan tidak bisa diperiksa");

    limited = null;
    await save();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(sent(`GET ${API}/${F1}/usage`)).toHaveLength(2);
  });

  it("kode bentrok tampil di isiannya; tanpa daftar peran batasnya terkunci; tanda data pribadi satu arah", async () => {
    setup({
      [`GET ${API}`]: () => page([{ ...FIELD, personal: true, editable_role_ids: [R1] }]),
      [`POST ${API}`]: () => problem(409, "custom_field.key_reserved"),
      "GET /api/v1/iam/roles": () => problem(403, "permission.denied"),
    });
    fireEvent.click(await screen.findByRole("button", { name: EDIT }));
    expect(screen.getByRole("checkbox", { name: /Berisi data pribadi/ })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Batasi pengisian ke peran tertentu" })).toBeDisabled();
    click("Batal");
    click("Tambah field");
    type(NAME, "Umur");
    type("Tipe isian", "integer");
    click("Simpan");
    expect(await screen.findByText("Kode ini pernah dipakai field dengan tipe lain. Gunakan kode berbeda.")).toBeInTheDocument();
    expect(screen.getByLabelText("Kode field")).toHaveAttribute("aria-invalid", "true");
  });
});

describe("Isian ↔ definisi", () => {
  it("membuat kode dari nama", () => {
    expect(keyFrom("  Kelas Pelanggan (A)")).toBe("kelas_pelanggan_a");
    expect(keyFrom("2026 Café No. 1")).toBe("cafe_no_1");
    expect(keyFrom("!!!")).toBe("");
    expect(keyFrom("x".repeat(60))).toHaveLength(40);
  });

  it("nilai opsi lama tetap, opsi baru unik, baris kosong dibuang", () => {
    const made = optionsOf([{ value: "baik", id: "Bagus", en: "" }, { value: "", id: "Baik", en: "" }, { value: "", id: "", en: "" }, { value: "", id: "***", en: "" }]);
    expect(made.map((o) => o.value)).toEqual(["baik", "baik_2", "opsi"]);
  });

  it("config yang tak ada di form dipertahankan; angka tanpa float", () => {
    const money = { ...FIELD, field_type: "money", config: { scale: 2, min: "0.00", currency: "IDR" } };
    expect(changesOf(valuesOf(money), money)).toEqual({});
    const edited = { ...valuesOf(money), max: "9007199254740993.25", min: "" };
    expect(changesOf(edited, money)).toEqual({ config: { scale: 2, currency: "IDR", max: "9007199254740993.25" } });
    const date = { ...FIELD, field_type: "date", config: { min: "2026-01-01" } };
    expect(bodyOf(valuesOf(date), date.config).config).toEqual({ min: "2026-01-01" });
    expect(bodyOf({ ...BLANK, field_type: "integer", min: "1" }).config).toEqual({ min: 1 });
    expect(mergeValues({ ...valuesOf(FIELD), required: true }, FIELD, { ...FIELD, filterable: false })).toMatchObject({ required: true, filterable: false });
  });

  it("memeriksa isian sebelum dikirim", () => {
    const ok = { ...BLANK, label_id: "A" };
    expect(validate(ok, "a")).toEqual({});
    expect(Object.keys(validate({ ...ok, field_type: "choice", options: [{ value: "x", id: "", en: "X" }] }, "1a"))).toEqual(["field_key", "options"]);
    expect(Object.keys(validate({ ...ok, field_type: "money", currency: "RP", scale: "7", min: "1.000,5" }, null))).toEqual(["currency", "scale", "limits"]);
    expect(Object.keys(validate({ ...ok, field_type: "integer", max: "1.5", sort_order: "x" }, null))).toEqual(["limits", "sort_order"]);
    expect(Object.keys(validate({ ...ok, max_length: "5000" }, null))).toEqual(["max_length"]);
    expect(Object.keys(validate({ ...ok, field_type: "relation" }, null))).toEqual(["target_model"]);
  });
});
