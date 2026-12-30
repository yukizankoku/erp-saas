import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { BRANCH_META_PATH, WAREHOUSE_META_PATH, branchMeta, warehouseMeta } from "./metaFixtures";

const C1 = "0192a000-0000-7000-8000-000000000001";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const row = { version: 3, company_id: C1, created_at: "2026-12-01T03:00:00Z", updated_at: "2026-12-01T03:00:00Z" };
const BRANCH = { ...row, id: B1, code: "JKT", name: "Jakarta", address: "Jl. Sudirman", timezone: "Asia/Jakarta" };
const WH = { ...row, id: "0192a000-0000-7000-8000-0000000000w1", code: "WH1", name: "Gudang Utama", branch_id: B1 };
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false });
const BR = "/api/v1/org/branches";
const WHP = "/api/v1/org/warehouses";

function setup(path: string, handlers: Record<string, (r: Request) => Response> = {}, companies = [{ id: C1, code: "C1", legal_name: "PT Alfa" }]) {
  const seen: { key: string; company: string | null; ifMatch: string | null; search: string }[] = [];
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => page(companies),
    [BRANCH_META_PATH]: () => jsonResponse(200, branchMeta()),
    [WAREHOUSE_META_PATH]: () => jsonResponse(200, warehouseMeta()),
    [`GET ${BR}`]: () => page([BRANCH]),
    [`GET ${BR}/${B1}`]: () => jsonResponse(200, BRANCH),
    [`GET ${WHP}`]: () => page([WH]),
    ...handlers,
  });
  const wrapped = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
    seen.push({ key: `${req.method} ${new URL(req.url).pathname}`, company: req.headers.get("x-company-id"), ifMatch: req.headers.get("if-match"), search: new URL(req.url).search });
    return f(input, init);
  });
  vi.stubGlobal("fetch", wrapped);
  window.history.pushState(null, "", path);
  return Object.assign(f, { seen });
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Cabang", () => {
  it("menampilkan daftar untuk company aktif", async () => {
    const f = setup("/org/branches");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Cabang" })).toBeInTheDocument();
    expect(await screen.findByText("Jakarta")).toBeInTheDocument();
    const list = f.seen.find((s) => s.key === `GET ${BR}`);
    expect(list?.company).toBe(C1);
    expect(new URLSearchParams(list?.search).get("company_id")).toBe(C1);
  });

  it("buat cabang sukses mengirim company_id dan memuat ulang", async () => {
    const f = setup("/org/branches", { [`POST ${BR}`]: () => jsonResponse(201, BRANCH) });
    render(<App />);
    await screen.findByText("Jakarta");
    fireEvent.change(screen.getByLabelText(/^Kode cabang/), { target: { value: " SBY " } });
    fireEvent.change(screen.getByLabelText(/^Nama cabang/), { target: { value: "Surabaya" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    expect(await screen.findByText("Cabang disimpan.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === `POST ${BR}`)?.body).toEqual({ company_id: C1, code: "SBY", name: "Surabaya" });
    await waitFor(() => expect(f.calls.filter((c) => c.key === `GET ${BR}`).length).toBe(2));
  });

  it("ubah cabang memakai PATCH dengan If-Match", async () => {
    const f = setup("/org/branches", { [`PATCH ${BR}/${B1}`]: () => jsonResponse(200, BRANCH) });
    render(<App />);
    await screen.findByText("Jakarta");
    fireEvent.click(screen.getByRole("button", { name: "Ubah JKT" }));
    await screen.findByDisplayValue("Jakarta");
    fireEvent.change(screen.getByLabelText(/^Nama cabang/), { target: { value: "Jakarta Pusat" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    await screen.findByText("Cabang disimpan.");
    expect(f.seen.find((s) => s.key.startsWith("PATCH"))?.ifMatch).toBe('"3"');
    expect(f.calls.find((c) => c.key.startsWith("PATCH"))?.body).toEqual({ name: "Jakarta Pusat" });
  });

  it("zona waktu: saran IANA, keterangan, dan dikosongkan = null", async () => {
    const f = setup("/org/branches", { [`PATCH ${BR}/${B1}`]: () => jsonResponse(200, BRANCH) });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Ubah JKT" }));
    const tz = await screen.findByDisplayValue("Asia/Jakarta");
    expect(tz).toHaveAccessibleDescription(/Kosong = ikut perusahaan/);
    expect((tz as HTMLInputElement).list?.querySelector('option[value="Asia/Makassar"]')).not.toBeNull();
    fireEvent.change(tz, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    await screen.findByText("Cabang disimpan.");
    expect(f.calls.find((c) => c.key.startsWith("PATCH"))?.body).toEqual({ timezone: null });
  });

  it("hapus cabang: konfirmasi, DELETE dengan If-Match, lalu muat ulang", async () => {
    const f = setup("/org/branches", { [`DELETE ${BR}/${B1}`]: () => new Response(null, { status: 204 }) });
    render(<App />);
    await screen.findByText("Jakarta");
    fireEvent.click(screen.getByRole("button", { name: "Hapus JKT" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/JKT akan dipindahkan ke Recycle Bin/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const del = f.seen.find((s) => s.key === `DELETE ${BR}/${B1}`);
    expect(del?.ifMatch).toBe('"3"');
    expect(del?.company).toBe(C1);
    await waitFor(() => expect(f.seen.filter((s) => s.key === `GET ${BR}`).length).toBe(2));
  });

  it("konflik versi saat hapus: pesan tetap di dialog, daftar dimuat ulang, coba lagi memakai versi baru", async () => {
    let n = 0;
    const f = setup("/org/branches", {
      [`GET ${BR}`]: () => page([n === 0 ? BRANCH : { ...BRANCH, version: 4 }]),
      [`DELETE ${BR}/${B1}`]: () => (n++ === 0 ? problem(409, "record.version_conflict") : new Response(null, { status: 204 })),
    });
    render(<App />);
    await screen.findByText("Jakarta");
    fireEvent.click(screen.getByRole("button", { name: "Hapus JKT" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus" }));
    expect(await within(dialog).findByRole("alert")).toBeInTheDocument();
    await waitFor(() => expect(f.seen.filter((s) => s.key === `GET ${BR}`).length).toBe(2));
    // Daftar dimuat ulang lewat ListView: tunggu sampai hasilnya diterapkan.
    await waitFor(() => expect(document.querySelector("table")).toHaveAttribute("aria-busy", "false"));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Hapus" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(f.seen.filter((s) => s.key === `DELETE ${BR}/${B1}`).map((s) => s.ifMatch)).toEqual(['"3"', '"4"']);
  });

  it("hapus cabang yang masih dipakai menyebut jenis datanya dan dialog tetap terbuka", async () => {
    const errors = ["warehouses", "contacts"].map((k) => ({ loc: ["used_by", k], code: "used", msg: "x" }));
    setup("/org/branches", {
      [`DELETE ${BR}/${B1}`]: () => jsonResponse(409, { code: "record.in_use", title: "x", errors }, "application/problem+json"),
    });
    render(<App />);
    await screen.findByText("Jakarta");
    fireEvent.click(screen.getByRole("button", { name: "Hapus JKT" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("masih dipakai data berikut");
    expect(within(dialog).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Gudang", "Kontak"]);
  });

  it("hapus massal: versi & company per baris, yang ditolak disebut, pilihan kosong, daftar dimuat ulang", async () => {
    const B2 = { ...BRANCH, id: "0192a000-0000-7000-8000-0000000000b2", code: "SBY", name: "Surabaya", version: 7 };
    const gone = new Set<string>();
    const f = setup("/org/branches", {
      [`GET ${BR}`]: () => page([BRANCH, B2].filter((b) => !gone.has(b.id))),
      [`DELETE ${BR}/${B1}`]: () => problem(409, "record.in_use"),
      [`DELETE ${BR}/${B2.id}`]: () => { gone.add(B2.id); return new Response(null, { status: 204 }); },
    });
    render(<App />);
    fireEvent.click(await screen.findByLabelText("Pilih baris JKT"));
    fireEvent.click(screen.getByLabelText("Pilih baris SBY"));
    fireEvent.click(screen.getByRole("button", { name: "Hapus yang dipilih" }));
    fireEvent.click(await screen.findByRole("button", { name: "Hapus 2 data" }));
    expect(await screen.findByText("1 data dipindahkan ke Recycle Bin.")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "1 data tidak bisa dihapus:" })).getByText("JKT")).toBeInTheDocument();
    const sent = f.seen.filter((s) => s.key.startsWith("DELETE"));
    expect(sent.map((s) => [s.key, s.ifMatch, s.company])).toEqual([[`DELETE ${BR}/${B1}`, '"3"', C1], [`DELETE ${BR}/${B2.id}`, '"7"', C1]]);
    fireEvent.click(screen.getByRole("button", { name: "Tutup" }));
    await waitFor(() => expect(screen.queryByText("Surabaya")).not.toBeInTheDocument());
    expect(screen.queryByText("1 dipilih")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Pilih baris JKT")).not.toBeChecked();
  });

  it("baris yang dihapus satuan keluar dari pilihan", async () => {
    const B2 = { ...BRANCH, id: "0192a000-0000-7000-8000-0000000000b2", code: "SBY", name: "Surabaya" };
    setup("/org/branches", { [`GET ${BR}`]: () => page([BRANCH, B2]), [`DELETE ${BR}/${B1}`]: () => new Response(null, { status: 204 }) });
    render(<App />);
    fireEvent.click(await screen.findByLabelText("Pilih baris JKT"));
    fireEvent.click(screen.getByLabelText("Pilih baris SBY"));
    expect(screen.getByText("2 dipilih")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hapus JKT" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Hapus" }));
    expect(await screen.findByText("1 dipilih")).toBeInTheDocument();
  });

  it("422 tampil per field dan 409 sebagai pesan", async () => {
    let n = 0;
    setup("/org/branches", {
      [`POST ${BR}`]: () =>
        n++ === 0
          ? jsonResponse(422, { code: "validation", title: "x", errors: [{ loc: ["body", "timezone"], msg: "bad", type: "value_error" }] }, "application/problem+json")
          : problem(409, "org.code_conflict"),
    });
    render(<App />);
    await screen.findByText("Jakarta");
    fireEvent.change(screen.getByLabelText(/^Kode cabang/), { target: { value: "X" } });
    fireEvent.change(screen.getByLabelText(/^Nama cabang/), { target: { value: "Y" } });
    fireEvent.change(screen.getByLabelText(/^Zona waktu cabang/), { target: { value: "Mars/Base" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    expect(await screen.findByText("Nilai tidak valid.")).toBeInTheDocument();
    expect(screen.getByLabelText(/^Zona waktu cabang/)).toHaveAttribute("aria-invalid", "true");
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    expect(await screen.findByText(/Kode ini sudah digunakan/)).toBeInTheDocument();
  });

  it("tanpa company aktif menampilkan pesan pilih company", async () => {
    setup("/org/branches", {}, []);
    render(<App />);
    expect(await screen.findByText(/Pilih perusahaan aktif/)).toBeInTheDocument();
  });
});

describe("Gudang", () => {
  it("menampilkan daftar dengan nama cabang", async () => {
    setup("/org/warehouses");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Gudang" })).toBeInTheDocument();
    const cell = await screen.findByText("Gudang Utama");
    await waitFor(() => expect(within(cell.closest("tr") as HTMLElement).getByText("JKT — Jakarta")).toBeInTheDocument());
  });

  it("buat gudang dengan cabang mengirim branch_id", async () => {
    const f = setup("/org/warehouses", { [`POST ${WHP}`]: () => jsonResponse(201, WH) });
    render(<App />);
    await screen.findByText("Gudang Utama");
    fireEvent.change(screen.getByLabelText(/^Kode gudang/), { target: { value: "WH2" } });
    fireEvent.change(screen.getByLabelText(/^Nama gudang/), { target: { value: "Gudang Dua" } });
    const branch = await screen.findByRole("combobox", { name: "Cabang (opsional)" });
    fireEvent.keyDown(branch, { key: "ArrowDown" });
    fireEvent.click(await screen.findByRole("option", { name: "JKT — Jakarta" }));
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    expect(await screen.findByText("Gudang disimpan.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === `POST ${WHP}`)?.body).toEqual({ company_id: C1, code: "WH2", name: "Gudang Dua", branch_id: B1 });
  });
});
