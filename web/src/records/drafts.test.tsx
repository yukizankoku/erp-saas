import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { warehouseMeta } from "../org/metaFixtures";
import { clearDrafts, draftKey, fits, loadDraft, readDraft, writeDraft } from "./drafts";
import type { FieldMeta } from "./meta";

const C1 = "0192a000-0000-7000-8000-000000000001";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const B2 = "0192a000-0000-7000-8000-0000000000b2";
const T1 = "0192a000-0000-7000-8000-0000000000f1";
const COMPANY = { id: C1, version: 1, code: "C1", legal_name: "PT Alfa", functional_currency: "IDR", timezone: "Asia/Jakarta" };
const ROW = { id: R1, version: 3, company_id: C1, code: "WH1", name: "Gudang Utama", branch_id: B1, branch_id_label: "Jakarta" };
const API = "/api/v1/demo/items";
const META = "GET /api/v1/meta/models/demo.item";
const PAGE = "/demo/items";
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length });
const meta = { ...warehouseMeta(true), key: "demo.item", endpoints: { base: "/demo/items" } };
const MENU = [{ key: "demo.item", label: "menu.org.warehouse", module: "demo", icon: "box", order: 1, route: PAGE, model: "demo.item", children: [] }];
const token = { ...TOKEN, access_token: `h.${btoa(JSON.stringify({ tid: T1 }))}.s` };
const key = (id?: string, userId = TOKEN.user.id) => draftKey({ userId, tenantId: T1, companyId: C1, model: "demo.item", id });

function setup(path: string, handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, token),
    "GET /api/v1/auth/tenants": () => jsonResponse(200, [{ tenant_id: T1, name: "Tenant Satu", slug: "satu" }]),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    "GET /api/v1/org/companies": () => page([COMPANY]),
    [META]: () => jsonResponse(200, meta),
    [`GET ${API}`]: () => page([ROW]),
    [`GET ${API}/${R1}`]: () => jsonResponse(200, ROW),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  return Object.assign(f, render(<App />));
}
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const RESTORED = /belum disimpan sudah dikembalikan/;

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Draf isian form", () => {
  it("isian kembali setelah form ditutup, hanya perubahan yang disimpan, dan hilang setelah tersimpan", async () => {
    let failures = 1;
    const f = setup(`${PAGE}?id=${R1}`, {
      [`PATCH ${API}/${R1}`]: () => (failures-- > 0 ? problem(500, "internal") : jsonResponse(200, { ...ROW, version: 4 })),
    });
    type(await screen.findByDisplayValue("Gudang Utama"), "Gudang Timur");
    expect(readDraft(key(R1))).toEqual({ version: 3, values: { name: "Gudang Timur" } });
    expect(JSON.stringify(localStorage)).not.toContain("Gudang Timur");

    click(/Kembali ke daftar/);
    fireEvent.click(await screen.findByRole("button", { name: "WH1" }));
    expect(await screen.findByDisplayValue("Gudang Timur")).toBeEnabled();
    expect(screen.getByText(RESTORED)).toBeInTheDocument();
    expect(screen.queryByText(/berubah sejak itu/)).toBeNull();
    expect(await seriousViolations(f.container)).toEqual([]);

    click("Simpan");
    await screen.findByRole("alert"); // gagal di server: isian tetap ada
    expect(readDraft(key(R1))?.values).toEqual({ name: "Gudang Timur" });
    click("Simpan");
    expect(await screen.findByText("Gudang disimpan.")).toBeVisible();
    expect(sessionStorage).toHaveLength(0);
    expect(f.calls.filter((c) => c.key.startsWith("PATCH")).at(-1)).toMatchObject({ body: { name: "Gudang Timur" }, ifMatch: '"3"' });
  });

  it("data yang berubah sejak itu: isian pengguna dipertahankan, sisanya terbaru, dan diberi tahu", async () => {
    writeDraft(key(R1), { version: 2, values: { name: "Gudang Timur" } });
    setup(`${PAGE}?id=${R1}`, { [`GET ${API}/${R1}`]: () => jsonResponse(200, { ...ROW, code: "WH2" }) });
    expect(await screen.findByDisplayValue("Gudang Timur")).toBeInTheDocument();
    expect(screen.getByLabelText(/^Kode/, { selector: "form input" })).toHaveValue("WH2");
    expect(screen.getByText(/dikembalikan: Nama\. Data ini berubah sejak itu/)).toBeInTheDocument();
    // Peringatannya bertahan walau isian disunting lagi: versi asal tidak diganti versi terbaru.
    type(screen.getByDisplayValue("Gudang Timur"), "Gudang Timur 2");
    expect(readDraft(key(R1))).toEqual({ version: 2, values: { name: "Gudang Timur 2" } });
    click("Buang isian");
    expect(screen.getByDisplayValue("Gudang Utama")).toBeInTheDocument();
    expect(screen.queryByText(RESTORED)).toBeNull();
    expect(document.activeElement?.closest("form")).not.toBeNull();
    expect(sessionStorage).toHaveLength(0);
  });

  it("record baru: isian kembali setelah aplikasi dimuat ulang, dan form berikutnya kosong", async () => {
    const first = setup(`${PAGE}?id=new`);
    const region = () => screen.findByRole("region", { name: "Tambah Gudang" });
    type(await within(await region()).findByLabelText(/^Nama/), "Baru");
    first.unmount();
    setup(`${PAGE}?id=new`, { [`POST ${API}`]: () => jsonResponse(201, ROW) });
    expect(await within(await region()).findByLabelText(/^Nama/)).toHaveValue("Baru");
    type(within(await region()).getByLabelText(/^Kode/), "WH9");
    click("Simpan");
    await screen.findByText("Gudang disimpan.");
    click("Baru");
    expect(await within(await region()).findByLabelText(/^Nama/)).toHaveValue("");
    expect(screen.queryByText(RESTORED)).toBeNull();
  });

  it("isian yang dikembalikan ke nilai semula tidak disimpan", async () => {
    setup(`${PAGE}?id=${R1}`);
    const name = await screen.findByDisplayValue("Gudang Utama");
    type(name, "Lain");
    type(name, "Gudang Utama");
    expect(sessionStorage).toHaveLength(0);
  });

  it("rujukan yang dikembalikan memakai nama tujuan yang baru, bukan nama lama dari baris", async () => {
    writeDraft(key(R1), { version: 3, values: { branch_id: B2 } });
    const branch = { ...warehouseMeta(true), key: "org.branch", titleField: "name", endpoints: { base: "/org/branches" } };
    setup(`${PAGE}?id=${R1}`, {
      "GET /api/v1/meta/models/org.branch": () => jsonResponse(200, branch),
      "GET /api/v1/org/branches": () => page([]),
      [`GET /api/v1/org/branches/${B2}`]: () => jsonResponse(200, { id: B2, version: 1, code: "SBY", name: "Surabaya" }),
    });
    await screen.findByText(RESTORED);
    await waitFor(() => expect((screen.getByLabelText(/^Cabang/, { selector: "form input" }) as HTMLInputElement).value).toMatch(/Surabaya/));
    expect(screen.queryByDisplayValue(/Jakarta/)).toBeNull();
  });

  it("field yang tak boleh ditulis dan record yang terkunci tidak memulihkan apa pun", async () => {
    writeDraft(key(R1), { version: 3, values: { name: "Gudang Timur", rahasia: "x" } });
    setup(`${PAGE}?id=${R1}`, { [META]: () => jsonResponse(200, { ...warehouseMeta(false), key: "demo.item", endpoints: { base: "/demo/items" } }) });
    expect(await screen.findByDisplayValue("Gudang Utama")).toBeDisabled();
    expect(screen.queryByText(RESTORED)).toBeNull();
  });

  it("pengguna lain yang masuk di tab yang sama tidak mewarisi draf", async () => {
    writeDraft(key(R1, "pengguna-lain"), { version: 3, values: { name: "Milik orang lain" } });
    writeDraft(key(R1), { version: 3, values: { name: "Milik saya" } });
    sessionStorage.setItem("lain", "tetap");
    setup(`${PAGE}?id=${R1}`);
    expect(await screen.findByDisplayValue("Milik saya")).toBeInTheDocument();
    expect(readDraft(key(R1, "pengguna-lain"))).toBeNull();
    clearDrafts();
    expect(Object.keys(sessionStorage)).toEqual(["lain"]);
  });

  it("pengguna berganti selagi form terbuka: isian hilang dari layar dan tidak tersimpan atas nama pengguna baru", async () => {
    const other = { ...token, user: { ...TOKEN.user, id: "0192a000-0000-7000-8000-0000000000e2", full_name: "Beni Baru" } };
    let current: typeof token = token;
    let expired = false;
    const f = setup(`${PAGE}?id=${R1}`, {
      "POST /api/v1/auth/refresh": () => { expired = false; return jsonResponse(200, current); },
      "GET /api/v1/meta/models/org.branch": () => jsonResponse(200, { ...warehouseMeta(true), key: "org.branch", titleField: "name", endpoints: { base: "/org/branches" } }),
      "GET /api/v1/org/branches": () => (expired ? problem(401, "auth.token_expired") : page([])),
    });
    type(await screen.findByDisplayValue("Gudang Utama"), "Rahasia A");
    expect(sessionStorage).toHaveLength(1);
    current = other; // tab lain: keluar, lalu orang lain masuk
    expired = true;
    const branch = screen.getByLabelText(/^Cabang/, { selector: "form input" });
    fireEvent.focus(branch);
    type(branch, "Sur");
    await waitFor(() => expect(f.calls.filter((c) => c.key === "POST /api/v1/auth/refresh")).toHaveLength(2));
    await waitFor(() => expect(screen.getByText(/berganti menjadi Beni Baru/)).toBeInTheDocument());
    expect(window.location.pathname).toBe("/");
    expect(screen.queryByDisplayValue("Rahasia A")).toBeNull();
    expect(sessionStorage).toHaveLength(0);
  });

  it("kolom redaksi (NPWP) tidak ditulis dan tidak dipulihkan", async () => {
    const fields = (meta.fields as unknown as FieldMeta[]).map((x) => (x.key === "name" ? { ...x, exportable: false } : x));
    writeDraft(key(R1), { version: 3, values: { name: "01.234" } });
    setup(`${PAGE}?id=${R1}`, { [META]: () => jsonResponse(200, { ...meta, fields }) });
    const name = await screen.findByDisplayValue("Gudang Utama");
    expect(screen.queryByText(RESTORED)).toBeNull();
    type(name, "02.345");
    expect(JSON.stringify(sessionStorage)).not.toContain("345");
  });

  it("data pribadi tidak ditulis, dan pengguna diberi tahu untuk mengisinya lagi", async () => {
    const fields = (meta.fields as unknown as FieldMeta[]).map((x) => (x.key === "code" ? { ...x, personal: true } : x));
    const f = setup(`${PAGE}?id=${R1}`, { [META]: () => jsonResponse(200, { ...meta, fields }) });
    type(await screen.findByDisplayValue("WH1"), "rahasia@contoh.id");
    expect(readDraft(key(R1))).toBeNull(); // hanya data pribadi yang diubah: tidak ada draf
    type(screen.getByDisplayValue("Gudang Utama"), "Gudang Timur");
    expect(readDraft(key(R1))).toEqual({ version: 3, values: { name: "Gudang Timur" }, omitted: ["code"] });
    expect(JSON.stringify(sessionStorage)).not.toContain("rahasia");

    f.unmount();
    setup(`${PAGE}?id=${R1}`, { [META]: () => jsonResponse(200, { ...meta, fields }) });
    expect(await screen.findByDisplayValue("Gudang Timur")).toBeInTheDocument();
    expect(screen.getByText(/dikembalikan: Nama\. Data pribadi tidak disimpan di browser, jadi isi lagi: Kode\./)).toBeInTheDocument();
    expect(screen.getByDisplayValue("WH1")).toBeInTheDocument();
    // Field lain disunting lagi: pengingatnya tidak hilang, kecuali drafnya dibuang.
    type(screen.getByDisplayValue("Gudang Timur"), "Gudang Barat");
    expect(readDraft(key(R1))).toEqual({ version: 3, values: { name: "Gudang Barat" }, omitted: ["code"] });
    click("Buang isian");
    type(screen.getByDisplayValue("Gudang Utama"), "Gudang Selatan");
    expect(readDraft(key(R1))).toEqual({ version: 3, values: { name: "Gudang Selatan" } });
  });

  it("draf lama yang memuat data pribadi dibersihkan saat form dibuka", async () => {
    const fields = (meta.fields as unknown as FieldMeta[]).map((x) => (x.key === "code" ? { ...x, personal: true } : x));
    writeDraft(key(R1), { version: 3, values: { name: "Gudang Timur", code: "rahasia" } });
    writeDraft(key(), { values: { code: "rahasia" } });
    setup(`${PAGE}?id=${R1}`, { [META]: () => jsonResponse(200, { ...meta, fields }) });
    expect(await screen.findByDisplayValue("Gudang Timur")).toBeInTheDocument();
    expect(screen.getByText(/jadi isi lagi: Kode\./)).toBeInTheDocument();
    expect(readDraft(key(R1))).toEqual({ version: 3, values: { name: "Gudang Timur" }, omitted: ["code"] });
    expect(loadDraft(key(), fields)).toBeNull();
    expect(JSON.stringify(sessionStorage)).not.toContain("rahasia");
  });

  it("nilai yang tidak lagi cocok dengan field-nya dibuang", () => {
    const f = (o: Partial<FieldMeta>): FieldMeta => ({ key: "x", labelKey: "x", type: "text", ...o });
    const options = [{ value: "a", labelKey: "a" }, { value: "1", labelKey: "b" }];
    const cases: [FieldMeta, unknown, boolean][] = [
      [f({}), "bebas", true], [f({}), null, true], [f({}), { toString: 1 }, false], [f({}), ["a"], false],
      [f({ type: "select", options }), "a", true], [f({ type: "select", options }), "", true], [f({ type: "select", options }), "lama", false],
      [f({ type: "number", options }), 1, true],
      [f({ type: "select", multiple: true, options }), ["a", "1"], true], [f({ type: "select", multiple: true, options }), ["a", "lama"], true], [f({ type: "select", multiple: true, options }), [{ a: 1 }], false],
      [f({ type: "select", multiple: true, options }), "a", false],
      [f({ type: "boolean" }), true, true], [f({ type: "boolean" }), "true", false],
      [f({ type: "money", custom: true }), { amount: "1", currency: "IDR" }, true], [f({ type: "money", custom: true }), { amount: { a: 1 } }, false],
      [f({ type: "money", custom: true }), "1", false], [f({ type: "money", custom: true }), [], false], [f({ type: "money", custom: true }), { toString: "x" }, false],
    ];
    expect(cases.map(([field, v]) => fits(field, v))).toEqual(cases.map(([, , ok]) => ok));
  });

  it("draf rusak diabaikan", async () => {
    for (const raw of ["{", "null", "[]", '{"values":null}', '{"values":"x"}']) {
      sessionStorage.setItem(key(), raw);
      expect(readDraft(key())?.values ?? null).toBeNull();
    }
    sessionStorage.setItem(key(R1), '{"version":3,"values":{"name":{"toString":1}}}');
    setup(`${PAGE}?id=${R1}`);
    expect(await screen.findByDisplayValue("Gudang Utama")).toBeInTheDocument();
  });
});
