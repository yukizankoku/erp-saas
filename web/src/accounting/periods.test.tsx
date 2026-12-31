import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { fiscalMonths, fiscalYearOf, monthEnd, previousMonthEnd } from "./months";

const C1 = "0192a000-0000-7000-8000-000000000001";
const COMPANY = { id: C1, version: 1, code: "C1", legal_name: "PT Alfa", functional_currency: "IDR", timezone: "Asia/Jakarta" };
const API = "/api/v1/accounting/periods";
const periods = (o: Record<string, unknown> = {}) => ({
  company_id: C1, locked_until: "2026-09-30", closable_until: "2026-11-30", fiscal_year_start_month: 1, can_close: true, can_reopen: true, ...o,
});

function setup(data = periods(), handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => jsonResponse(200, { items: [COMPANY], page: 1, page_size: 50, has_more: false, total: 1 }),
    [`GET ${API}`]: () => jsonResponse(200, data),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/accounting/periods");
  return Object.assign(f, render(<App />));
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Bulan tahun fiskal", () => {
  it("menghitung akhir bulan, termasuk kabisat dan pergantian tahun", () => {
    expect(monthEnd(2028, 2)).toBe("2028-02-29");
    expect(previousMonthEnd("2026-01-31")).toBe("2025-12-31");
    expect(fiscalMonths(2026, 4).at(0)).toBe("2026-04-30");
    expect(fiscalMonths(2026, 4).at(-1)).toBe("2027-03-31");
    expect([fiscalYearOf("2027-03-31", 4), fiscalYearOf("2027-04-30", 4)]).toEqual([2026, 2027]);
  });
});

describe("Halaman periode akuntansi", () => {
  it("menutup sampai bulan yang dipilih dengan kunci yang sedang tampil", async () => {
    const f = setup(periods(), { [`POST ${API}/close`]: () => jsonResponse(200, periods({ locked_until: "2026-11-30" })) });
    expect(await screen.findByText("Ditutup sampai 30 September 2026.")).toBeInTheDocument();
    expect(await seriousViolations(f.container)).toEqual([]);
    const row = (name: string) => within(screen.getByRole("cell", { name }).closest("tr")!);
    expect(row("Oktober 2026").getByText("Terbuka")).toBeInTheDocument();
    expect(row("Desember 2026").getByText("Belum berakhir")).toBeInTheDocument();
    expect(row("Desember 2026").queryByRole("button")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Tutup sampai November 2026" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Tutup" }));
    expect(await screen.findByText("Ditutup sampai 30 November 2026.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === `POST ${API}/close`)?.body).toEqual({ company_id: C1, expected: "2026-09-30", until: "2026-11-30" });
  });

  it("membuka lagi wajib dengan alasan; bila sudah diubah orang lain, data dimuat ulang", async () => {
    const f = setup(periods(), { [`POST ${API}/reopen`]: () => problem(409, "record.version_conflict") });
    fireEvent.click(await screen.findByRole("button", { name: "Buka lagi mulai Agustus 2026" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "Buka lagi" }));
    expect(await dialog.findByText("Isi alasannya.")).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
    fireEvent.change(dialog.getByLabelText("Alasan membuka kembali"), { target: { value: " Faktur terlambat " } });
    fireEvent.click(dialog.getByRole("button", { name: "Buka lagi" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Data telah diubah oleh pengguna lain.");
    await waitFor(() => expect(f.calls.filter((c) => c.key === `GET ${API}`)).toHaveLength(2));
    expect(f.calls.find((c) => c.key === `POST ${API}/reopen`)?.body).toEqual({
      company_id: C1, expected: "2026-09-30", until: "2026-07-31", reason: "Faktur terlambat",
    });
  });

  it("tanpa izin mengubah hanya menampilkan status, per tahun fiskal perusahaan", async () => {
    setup(periods({ locked_until: null, fiscal_year_start_month: 4, can_close: false, can_reopen: false }));
    expect(await screen.findByText("Belum ada periode yang ditutup.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Tahun fiskal 2026/2027" })).toBeInTheDocument();
    expect(screen.getAllByRole("cell")[0]).toHaveTextContent("April 2026");
    expect(screen.queryByRole("button", { name: /^Tutup sampai/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Tahun fiskal sebelumnya" }));
    expect(screen.getByRole("heading", { name: "Tahun fiskal 2025/2026" })).toBeInTheDocument();
  });

  it("menjelaskan penolakan izin", async () => {
    setup(periods(), { [`GET ${API}`]: () => problem(403, "permission.denied") });
    expect(await screen.findByText("Anda tidak punya izin melihat periode akuntansi.")).toBeInTheDocument();
  });
});
