import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { I18nProvider } from "../i18n-context";
import { createMemoryDataSource, createMemoryLookupSource } from "./datasource";
import { DEMO_ROLES, DEMO_USERS, customerModel, generateCustomers } from "./demo";
import { FormView } from "./FormView";
import { ListView } from "./ListView";
import { createLocalSavedViewStore, validateViewName } from "./savedViews";
import type { Can, ModelMeta } from "./meta";

const admin: Can = (p) => DEMO_ROLES.admin!.includes(p);
const ROWS = generateCustomers(400);
const ds = () => createMemoryDataSource(customerModel, ROWS);
const wrap = (ui: React.ReactElement) => render(<I18nProvider>{ui}</I18nProvider>);
const list = (extra: Partial<React.ComponentProps<typeof ListView>> = {}) =>
  <ListView model={customerModel} dataSource={ds()} can={admin} debounceMs={5} {...extra} />;

beforeEach(() => localStorage.clear());

const saveView = (name: string) => {
  fireEvent.change(screen.getByLabelText("Nama tampilan"), { target: { value: name } });
  fireEvent.click(screen.getByRole("button", { name: "Simpan tampilan saat ini" }));
};

describe("saved view", () => {
  it("simpan, terapkan, default saat mount, hapus", async () => {
    const { unmount } = wrap(list());
    await screen.findAllByTestId("row");
    fireEvent.change(screen.getByLabelText("Kelompokkan"), { target: { value: "kind" } });
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Pelanggan 1" } });
    saveView("Grosir saya");
    expect(await screen.findByRole("button", { name: "Terapkan tampilan Grosir saya" })).toBeInTheDocument();
    const stored = JSON.parse(localStorage.getItem("erp.user.demo.-.views.demo_customer")!);
    expect(stored[0]).toMatchObject({ name: "Grosir saya", search: "Pelanggan 1", groupBy: "kind" });

    fireEvent.click(screen.getByRole("button", { name: "Jadikan Grosir saya default" }));
    await screen.findByRole("button", { name: "Jadikan Grosir saya default", pressed: true });
    unmount();
    wrap(list());
    // default dipakai saat mount
    await screen.findByRole("button", { name: "Terapkan tampilan Grosir saya" });
    expect(screen.getByLabelText("Kelompokkan")).toHaveValue("kind");
    expect(screen.getByRole("searchbox")).toHaveValue("Pelanggan 1");
    await screen.findAllByTestId("group");

    fireEvent.change(screen.getByLabelText("Kelompokkan"), { target: { value: "" } });
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Terapkan tampilan Grosir saya" }));
    expect(screen.getByRole("searchbox")).toHaveValue("Pelanggan 1");
    expect(screen.getByLabelText("Kelompokkan")).toHaveValue("kind");

    fireEvent.click(screen.getByRole("button", { name: "Hapus tampilan Grosir saya" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Terapkan tampilan Grosir saya" })).toBeNull());
    expect(JSON.parse(localStorage.getItem("erp.user.demo.-.views.demo_customer")!)).toEqual([]);
  });

  it("validasi nama: wajib, <= 60, unik", async () => {
    wrap(list());
    await screen.findAllByTestId("row");
    saveView("  ");
    expect(screen.getByRole("alert")).toHaveTextContent("Nama wajib diisi.");
    saveView("x".repeat(61));
    expect(screen.getByRole("alert")).toHaveTextContent("maksimal 60");
    saveView("A");
    await screen.findByRole("button", { name: "Terapkan tampilan A" });
    saveView("a");
    expect(screen.getByRole("alert")).toHaveTextContent("sudah ada");
    expect(validateViewName("B", [])).toBeNull();
  });

  it("storage melempar / berisi sampah: tidak crash", async () => {
    localStorage.setItem("erp.user.demo.-.views.demo_customer", "{rusak");
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
    expect(await createLocalSavedViewStore("m").list()).toEqual([]);
    wrap(list());
    await screen.findAllByTestId("row");
    saveView("Aman");
    expect(screen.getByRole("searchbox")).toBeInTheDocument();
    get.mockRestore();
    set.mockRestore();
  });

  it("view lama dengan field tanpa izin baca dibersihkan saat diterapkan", async () => {
    await createLocalSavedViewStore("erp.user.demo.-.views.demo_customer").save({
      name: "Lama", search: "", filters: {}, sort: { key: "credit_limit", dir: "asc" }, columns: ["name", "credit_limit"], groupBy: "credit_limit",
    });
    wrap(list({ can: () => false }));
    await screen.findAllByTestId("row");
    fireEvent.click(await screen.findByRole("button", { name: "Terapkan tampilan Lama" }));
    expect(screen.queryByRole("columnheader", { name: /Batas kredit/ })).toBeNull();
    expect(screen.getByLabelText("Kelompokkan")).toHaveValue("");
  });
});

describe("group by", () => {
  it("header grup + jumlah, collapse/expand, tetap virtual, hanya field yang boleh", async () => {
    wrap(list());
    await screen.findAllByTestId("row");
    const sel = screen.getByLabelText("Kelompokkan");
    const opts = within(sel).getAllByRole("option").map((o) => o.textContent);
    expect(opts).toEqual(expect.arrayContaining(["Jenis", "Aktif", "Kota", "Sales", "Status"]));
    expect(opts).not.toContain("Batas kredit");
    expect(opts).not.toContain("NPWP");
    expect(opts).not.toContain("Nama");
    fireEvent.change(sel, { target: { value: "kind" } });
    const headers = await screen.findAllByTestId("group");
    expect(headers.length).toBeGreaterThanOrEqual(1);
    const first = within(headers[0]!).getByRole("button");
    expect(first).toHaveAttribute("aria-expanded", "true");
    expect(first).toHaveTextContent(/\(\d+\)/);
    const rowsBefore = screen.getAllByTestId("row").length;
    fireEvent.click(first);
    expect(within(screen.getAllByTestId("group")[0]!).getByRole("button")).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryAllByTestId("row").length).toBeLessThan(rowsBefore);
    fireEvent.click(within(screen.getAllByTestId("group")[0]!).getByRole("button"));
    expect(screen.getAllByTestId("row").length).toBe(rowsBefore);
    expect(rowsBefore).toBeLessThan(30);
  });

  it("datasource in-memory: grup terurut, count seluruh hasil, paginasi tetap", async () => {
    const r = await ds().fetchPage({ page: 1, pageSize: 50, search: "", filters: {}, sort: null, groupBy: "kind" });
    expect(r.rows).toHaveLength(50);
    expect(r.total).toBe(400);
    expect(r.groups!.map((g) => g.key)).toEqual(["corporate", "retail", "wholesale"].slice(0, r.groups!.length));
    expect(r.groups![0]!.count).toBeGreaterThan(50);
  });

  it("field tanpa izin baca tidak muncul di pilihan group by", async () => {
    const model: ModelMeta = { ...customerModel, fields: customerModel.fields.map((f) => (f.key === "kind" ? { ...f, readPerm: "x.kind" } : f)) };
    wrap(<ListView model={model} dataSource={createMemoryDataSource(model, ROWS)} can={() => false} />);
    await screen.findAllByTestId("row");
    const opts = within(screen.getByLabelText("Kelompokkan")).getAllByRole("option").map((o) => o.textContent);
    expect(opts).not.toContain("Jenis");
    expect(opts).toContain("Kota");
  });

  it("menampilkan label referensi di list", async () => {
    wrap(list());
    expect((await screen.findAllByText("Andi Pratama")).length).toBeGreaterThan(0);
  });

  it("axe: bersih dengan panel tampilan & group", async () => {
    const { container } = wrap(list());
    await screen.findAllByTestId("row");
    fireEvent.change(screen.getByLabelText("Kelompokkan"), { target: { value: "city" } });
    await screen.findAllByTestId("group");
    expect(await seriousViolations(container)).toEqual([]);
  });
});

describe("Lookup (FormView)", () => {
  const lookups = { demo_user: createMemoryLookupSource(DEMO_USERS) };
  const form = (can: Can = admin) => wrap(<FormView model={customerModel} can={can} lookups={lookups} initial={{ id: "1", code: "C", name: "N", status: "draft" }} />);

  it("keyboard: panah, Enter memilih, Escape menutup; menampilkan label", async () => {
    form();
    const cb = screen.getByRole("combobox", { name: "Sales" });
    expect(cb).toHaveAttribute("aria-expanded", "false");
    fireEvent.change(cb, { target: { value: "i" } });
    const lb = await screen.findByRole("listbox");
    expect(cb).toHaveAttribute("aria-expanded", "true");
    expect(cb).toHaveAttribute("aria-controls", lb.id);
    const opts = within(lb).getAllByRole("option");
    expect(cb.getAttribute("aria-activedescendant")).toBe(opts[0]!.id);
    fireEvent.keyDown(cb, { key: "ArrowDown" });
    expect(cb.getAttribute("aria-activedescendant")).toBe(opts[1]!.id);
    fireEvent.keyDown(cb, { key: "ArrowUp" });
    fireEvent.keyDown(cb, { key: "ArrowUp" });
    expect(cb.getAttribute("aria-activedescendant")).toBe(opts[opts.length - 1]!.id);
    const wanted = opts[opts.length - 1]!.textContent;
    fireEvent.keyDown(cb, { key: "Enter" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(cb).toHaveValue(wanted);
    // Escape menutup & mengembalikan label terpilih
    fireEvent.change(cb, { target: { value: "zzz" } });
    fireEvent.keyDown(cb, { key: "Escape" });
    expect(cb).toHaveValue(wanted);
    expect(cb).toHaveAttribute("aria-expanded", "false");
  });

  it("debounce pencarian & pesan kosong", async () => {
    const search = vi.fn(lookups.demo_user.search);
    wrap(<FormView model={customerModel} can={admin} lookups={{ demo_user: { search } }} initial={{ id: "1" }} />);
    const cb = screen.getByRole("combobox", { name: "Sales" });
    for (const v of ["a", "an", "and"]) fireEvent.change(cb, { target: { value: v } });
    await waitFor(() => expect(search).toHaveBeenCalled());
    expect(search).toHaveBeenCalledTimes(1);
    expect(search).toHaveBeenCalledWith("and");
    fireEvent.change(cb, { target: { value: "qqq" } });
    await waitFor(() => expect(screen.getByRole("status", { name: "" })).toBeInTheDocument());
    await waitFor(() => expect(screen.getAllByRole("status").some((s) => s.textContent === "Tidak ada hasil.")).toBe(true));
  });

  it("field referensi tanpa izin baca tidak tampil di form", () => {
    const model: ModelMeta = { ...customerModel, fields: customerModel.fields.map((f) => (f.key === "sales" ? { ...f, readPerm: "x.sales" } : f)) };
    wrap(<FormView model={model} can={() => false} lookups={lookups} initial={{ id: "1" }} />);
    expect(screen.queryByRole("combobox", { name: "Sales" })).toBeNull();
  });

  it("axe: bersih saat listbox terbuka", async () => {
    const { container } = form();
    fireEvent.change(screen.getByRole("combobox", { name: "Sales" }), { target: { value: "a" } });
    await screen.findByRole("listbox");
    expect(await seriousViolations(container)).toEqual([]);
  });
});
