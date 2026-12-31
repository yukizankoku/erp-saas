import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { CHOICES, jsonResponse, mockApi, TOKEN } from "../auth/test-utils";
import { COMPANY_META_PATH, companyMeta } from "./metaFixtures";

const C1 = {
  id: "0192a000-0000-7000-8000-000000000001",
  version: 1,
  code: "PT1",
  legal_name: "PT Satu",
  npwp: null,
  address: null,
  logo_key: null,
  functional_currency: "IDR",
  timezone: "Asia/Jakarta",
  default_language: "id",
  fiscal_year_start_month: 1,
  settings: {},
  created_at: "2026-12-01T03:00:00Z",
  updated_at: "2026-12-01T03:00:00Z",
};
const leaf = (key: string, route: string) => ({ key, label: `menu.${key}`, module: "core", icon: "gear", order: 1, route, children: [] });
const MENU = [
  { ...leaf("org", ""), route: null, children: [leaf("org.company", "/org/companies"), leaf("org.branch", "/org/branches")] },
  leaf("iam.member", "/iam/members"),
];
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false });

function setup(companies: () => unknown[], path: string, extra: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()),
    "GET /api/v1/org/companies": () => page(companies()),
    [CHOICES]: () => page(companies().map((c) => ({ id: (c as typeof C1).id, code: (c as typeof C1).code, legal_name: (c as typeof C1).legal_name }))),
    ...extra,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  return f;
}

beforeEach(() => localStorage.clear());

describe("Langkah awal (#26)", () => {
  it("Beranda tanpa perusahaan: langkah dari menu, perusahaan ditandai 'Mulai di sini'", async () => {
    setup(() => [], "/");
    render(<App />);
    const steps = await screen.findByRole("region", { name: "Langkah awal" });
    expect(await within(steps).findByText("Mulai di sini")).toBeInTheDocument();
    expect(within(steps).getByRole("link", { name: "Buat perusahaan pertama" })).toHaveAttribute("href", "/org/companies");
    expect(within(steps).getByRole("link", { name: "Tambah cabang" })).toBeInTheDocument();
    expect(within(steps).getByRole("link", { name: "Undang anggota tim" })).toBeInTheDocument();
    // Modul tidak ada di menu pengguna → langkahnya tidak ditampilkan.
    expect(within(steps).queryByRole("link", { name: "Pilih modul" })).toBeNull();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("Beranda dengan perusahaan: langkah perusahaan selesai", async () => {
    setup(() => [C1], "/");
    render(<App />);
    const steps = await screen.findByRole("region", { name: "Langkah awal" });
    expect(await within(steps).findByText("Selesai")).toBeInTheDocument();
    expect(within(steps).queryByText("Mulai di sini")).toBeNull();
  });

  it("halaman Perusahaan: panduan saat kosong, lalu ke Beranda setelah perusahaan pertama dibuat", async () => {
    let rows: unknown[] = [];
    setup(() => rows, "/org/companies", {
      "POST /api/v1/org/companies": () => {
        rows = [C1];
        return jsonResponse(201, C1);
      },
    });
    render(<App />);
    expect(await screen.findByRole("region", { name: "Buat perusahaan pertama Anda" })).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
    const form = within(screen.getByRole("region", { name: "Tambah perusahaan" }));
    fireEvent.change(form.getByLabelText(/^Kode/), { target: { value: "PT1" } });
    fireEvent.change(form.getByLabelText(/^Nama legal/), { target: { value: "PT Satu" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    // Ke Beranda: langkah perusahaan selesai.
    // `main` di-mount ulang saat company aktif berubah → cari ulang dari `screen`.
    expect(await screen.findByText("Selesai")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
    expect(screen.getByRole("region", { name: "Langkah awal" })).toBeInTheDocument();
  });
});
