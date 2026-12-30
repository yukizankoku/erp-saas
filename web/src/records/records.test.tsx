import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { I18nProvider } from "../i18n-context";
import { createMemoryDataSource } from "./datasource";
import { DEMO_ROLES, customerModel, generateCustomers } from "./demo";
import { FormView } from "./FormView";
import { ListView } from "./ListView";
import type { Can } from "./meta";

const admin: Can = (p) => DEMO_ROLES.admin!.includes(p);
const viewer: Can = () => false;
const ROWS = generateCustomers(10_000);
const ds = () => createMemoryDataSource(customerModel, ROWS);
const wrap = (ui: React.ReactElement) => render(<I18nProvider>{ui}</I18nProvider>);

beforeEach(() => localStorage.clear());

describe("ListView", () => {
  it("tidak merender kolom tanpa izin baca", async () => {
    const { unmount } = wrap(<ListView model={customerModel} dataSource={ds()} can={viewer} />);
    await screen.findAllByTestId("row");
    expect(screen.queryByRole("columnheader", { name: /Batas kredit/ })).toBeNull();
    expect(screen.getByRole("columnheader", { name: /Nama/ })).toBeInTheDocument();
    unmount();
    wrap(<ListView model={customerModel} dataSource={ds()} can={admin} />);
    await screen.findAllByTestId("row");
    expect(screen.getByRole("columnheader", { name: /Batas kredit/ })).toBeInTheDocument();
  });

  it("10.000 baris: paginasi server + hanya jendela baris dirender", async () => {
    wrap(<ListView model={customerModel} dataSource={ds()} can={admin} pageSize={500} />);
    const rows = await screen.findAllByTestId("row");
    expect(screen.getByText("10000 data")).toBeInTheDocument();
    expect(rows.length).toBeLessThan(30);
    const sc = screen.getByRole("region", { name: "Contoh Pelanggan" });
    fireEvent.scroll(sc, { target: { scrollTop: 40 * 300 } });
    await waitFor(() => expect(screen.getByText("Pelanggan 301")).toBeInTheDocument());
    expect(screen.getAllByTestId("row").length).toBeLessThan(30);
  });

  it("cari (debounce), pilih baris + slot bulk, pilihan kolom tersimpan", async () => {
    const spy = vi.spyOn(ds(), "fetchPage");
    const src = { fetchPage: spy as unknown as ReturnType<typeof ds>["fetchPage"] };
    wrap(<ListView model={customerModel} dataSource={src} can={admin} debounceMs={20}
      bulkActions={(rows) => <button>bulk {rows.length}</button>} />);
    await screen.findAllByTestId("row");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Pelanggan 9999" } });
    await waitFor(() => expect(screen.getAllByTestId("row")).toHaveLength(1));
    fireEvent.click(screen.getByLabelText("Pilih baris C-09999"));
    expect(screen.getByText("bulk 1")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Sejak"));
    expect(JSON.parse(localStorage.getItem("erp.user.demo.-.cols.demo_customer")!)).toContain("since");
    expect(screen.getByRole("button", { name: "Impor" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Ekspor" })).toBeDisabled();
  });

  it("axe: tanpa pelanggaran serius", async () => {
    const { container } = wrap(<ListView model={customerModel} dataSource={ds()} can={admin} />);
    await screen.findAllByTestId("row");
    expect(await seriousViolations(container)).toEqual([]);
  });
});

const draftRec = { id: "1", code: "C-1", name: "Budi", status: "draft", credit_limit: "100" };

describe("FormView", () => {
  it("field tanpa izin baca tidak dirender; tanpa izin tulis read-only", () => {
    const { unmount } = wrap(<FormView model={customerModel} can={viewer} initial={draftRec} />);
    expect(screen.queryByLabelText(/Batas kredit/)).toBeNull();
    expect(screen.queryByRole("tab", { name: "Keuangan" })).toBeNull();
    expect(screen.getByLabelText(/Nama/)).toBeEnabled();
    unmount();
    wrap(<FormView model={customerModel} can={(p) => p === "demo.customer.finance.read"} initial={draftRec} />);
    expect(screen.getByRole("tab", { name: "Keuangan" })).toBeInTheDocument();
  });

  it("tombol aksi: hanya jika izin & state cocok", () => {
    const { unmount } = wrap(<FormView model={customerModel} can={(p) => p === "demo.customer.submit"} initial={draftRec} />);
    expect(screen.getByRole("button", { name: "Ajukan" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Setujui" })).toBeNull(); // izin tak ada
    expect(screen.queryByRole("button", { name: "Batalkan" })).toBeNull();
    unmount();
    wrap(<FormView model={customerModel} can={admin} initial={{ ...draftRec, status: "approved" }} />);
    expect(screen.queryByRole("button", { name: "Ajukan" })).toBeNull(); // state salah
    expect(screen.queryByRole("button", { name: "Setujui" })).toBeNull();
    expect(screen.getByRole("button", { name: "Batalkan" })).toBeInTheDocument();
  });

  it("aksi berisiko meminta konfirmasi", async () => {
    const onAction = vi.fn();
    wrap(<FormView model={customerModel} can={admin} initial={draftRec} onAction={onAction} />);
    fireEvent.click(screen.getByRole("button", { name: "Batalkan" }));
    const dlg = await screen.findByRole("dialog");
    expect(onAction).not.toHaveBeenCalled();
    fireEvent.click(within(dlg).getByRole("button", { name: "Batalkan" }));
    expect(onAction).toHaveBeenCalledOnce();
    expect(onAction.mock.calls[0]![1]).toMatchObject({ status: "cancelled" });
  });

  it("aksi tidak berisiko langsung jalan", () => {
    const onAction = vi.fn();
    wrap(<FormView model={customerModel} can={admin} initial={draftRec} onAction={onAction} />);
    fireEvent.click(screen.getByRole("button", { name: "Ajukan" }));
    expect(onAction).toHaveBeenCalledOnce();
  });

  it("validasi inline: wajib & angka", () => {
    const onSave = vi.fn();
    wrap(<FormView model={customerModel} can={admin} onSave={onSave} />);
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    const code = screen.getByLabelText(/Kode/);
    expect(code).toHaveAttribute("aria-invalid", "true");
    expect(screen.getAllByText("Wajib diisi.").length).toBe(2);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Keuangan" }));
    fireEvent.change(screen.getByLabelText(/Batas kredit/), { target: { value: "abc" } });
    fireEvent.blur(screen.getByLabelText(/Batas kredit/));
    expect(screen.getByText(/Masukkan angka yang valid/)).toBeInTheDocument();
    expect(onSave).not.toHaveBeenCalled();
  });

  it("autosave draft & restore", async () => {
    const draft = "erp.draft.demo:::demo_customer:1";
    const first = wrap(<FormView model={customerModel} can={admin} initial={draftRec} />);
    fireEvent.change(screen.getByLabelText(/Nama/), { target: { value: "Siti" } });
    expect(sessionStorage.getItem(draft)).toContain("Siti");
    expect(sessionStorage.getItem(draft)).not.toContain("C-1"); // hanya yang diubah
    expect(JSON.stringify(localStorage)).not.toContain("Siti");
    first.unmount();
    wrap(<FormView model={customerModel} can={admin} initial={draftRec} />);
    expect(screen.getByLabelText(/Nama/)).toHaveValue("Siti");
    expect(screen.getByRole("status")).toHaveTextContent("belum disimpan sudah dikembalikan");
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Buang isian" })));
    expect(screen.getByLabelText(/Nama/)).toHaveValue("Budi");
    expect(sessionStorage.getItem(draft)).toBeNull();
  });

  it("panel samping berisi tab placeholder; axe bersih", async () => {
    const { container } = wrap(<FormView model={customerModel} can={admin} initial={draftRec} />);
    for (const n of ["Aktivitas", "Riwayat", "Lampiran", "Approval"]) expect(screen.getByRole("tab", { name: n })).toBeInTheDocument();
    expect(await seriousViolations(container)).toEqual([]);
  });
});
