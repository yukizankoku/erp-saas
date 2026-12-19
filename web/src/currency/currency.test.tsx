import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";

const R1 = {
  id: "0192a000-0000-7000-8000-000000000001",
  version: 1,
  company_id: null,
  from_currency: "USD",
  to_currency: "IDR",
  rate_type: "transaction",
  rate_date: "2026-12-01",
  rate: "16250.5000000000",
  source: "manual",
  created_at: "2026-12-01T03:00:00Z",
  updated_at: "2026-12-01T03:00:00Z",
};
const CURS = [
  { code: "USD", name: "US Dollar", minor_unit: 2, active: true },
  { code: "IDR", name: "Rupiah", minor_unit: 0, active: true },
];
const LIST = "GET /api/v1/currency/rates";
const PUT = "PUT /api/v1/currency/rates";

function setup(handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/currency/currencies": () => jsonResponse(200, CURS),
    [LIST]: () => jsonResponse(200, { items: [R1], page: 1, page_size: 50, has_more: false }),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/settings/exchange-rates");
  return f;
}
const fill = async (rate: string) => {
  await screen.findAllByRole("option", { name: "USD — US Dollar", hidden: true });
  fireEvent.change(screen.getByLabelText("Dari mata uang", { selector: "#rate-form-from_currency" }), { target: { value: "USD" } });
  fireEvent.change(screen.getByLabelText("Ke mata uang", { selector: "#rate-form-to_currency" }), { target: { value: "IDR" } });
  fireEvent.change(screen.getByLabelText("Tanggal berlaku"), { target: { value: "2026-12-02" } });
  fireEvent.change(screen.getByLabelText(/^Kurs \(/), { target: { value: rate } });
  fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
};

beforeEach(() => localStorage.clear());

describe("Kurs mata uang", () => {
  it("menampilkan tabel kurs tanpa pelanggaran axe", async () => {
    setup();
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Kurs Mata Uang" })).toBeInTheDocument();
    expect(await screen.findByText("16250.5000000000")).toBeInTheDocument();
    expect(screen.getByText("Seluruh tenant")).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("filter diteruskan ke query API", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("16250.5000000000");
    await screen.findAllByRole("option", { name: "USD — US Dollar", hidden: true });
    fireEvent.change(screen.getByLabelText("Dari mata uang", { selector: "#rf-from" }), { target: { value: "USD" } });
    fireEvent.change(screen.getByLabelText("Tipe kurs", { selector: "#rf-type" }), { target: { value: "tax" } });
    fireEvent.change(screen.getByLabelText("Dari tanggal"), { target: { value: "2026-12-01" } });
    await waitFor(() => {
      const last = (f as unknown as { mock: { calls: [Request | string][] } }).mock.calls
        .map((c) => (c[0] instanceof Request ? c[0].url : String(c[0])))
        .filter((u) => u.includes("/currency/rates"))
        .pop();
      const q = new URL(last ?? "http://x/").searchParams;
      expect(q.get("from")).toBe("USD");
      expect(q.get("rate_type")).toBe("tax");
      expect(q.get("date_from")).toBe("2026-12-01");
    });
  });

  it("submit PUT mengirim rate sebagai string dan memuat ulang daftar", async () => {
    const f = setup({ [PUT]: () => jsonResponse(200, R1) });
    render(<App />);
    await screen.findByText("16250.5000000000");
    await fill("16300.25");
    expect(await screen.findByText("Kurs disimpan.")).toBeInTheDocument();
    const put = f.calls.find((c) => c.key === PUT);
    expect(put?.body).toEqual({ from_currency: "USD", to_currency: "IDR", rate_date: "2026-12-02", rate: "16300.25", rate_type: "transaction", source: "manual" });
    expect(typeof (put?.body as { rate: unknown }).rate).toBe("string");
    expect(f.calls.filter((c) => c.key === LIST).length).toBe(2);
  });

  it("validasi klien menolak kurs nol/negatif/non-desimal tanpa request", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("16250.5000000000");
    for (const bad of ["0", "0.000", "-1", "1e3", "abc"]) {
      await fill(bad);
      expect(await screen.findByText(/Kurs harus angka desimal positif/)).toBeInTheDocument();
    }
    expect(f.calls.some((c) => c.key === PUT)).toBe(false);
  });

  it("422 per field ditampilkan di field kurs", async () => {
    setup({
      [PUT]: () =>
        jsonResponse(422, { code: "validation", title: "x", errors: [{ loc: ["body", "rate"], msg: "bad", type: "string_pattern_mismatch" }] }, "application/problem+json"),
    });
    render(<App />);
    await screen.findByText("16250.5000000000");
    await fill("1");
    expect(await screen.findByText("Nilai tidak valid.")).toBeInTheDocument();
    expect(screen.getByLabelText(/^Kurs \(/)).toHaveAttribute("aria-invalid", "true");
  });

  it("403 pada daftar dan pada simpan ditangani", async () => {
    setup({ [LIST]: () => problem(403, "permission.denied") });
    const first = render(<App />);
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat kurs.")).toBeInTheDocument();
    first.unmount();

    setup({ [PUT]: () => problem(403, "permission.denied") });
    render(<App />);
    await screen.findByText("16250.5000000000");
    await fill("1");
    expect(await screen.findByText("Anda tidak memiliki izin untuk mengubah kurs.")).toBeInTheDocument();
  });

  it("kosong dan galat 500 dengan coba lagi", async () => {
    setup({ [LIST]: () => jsonResponse(200, { items: [], page: 1, page_size: 50, has_more: false }) });
    const first = render(<App />);
    expect(await screen.findByText("Belum ada kurs.")).toBeInTheDocument();
    first.unmount();
    setup({ [LIST]: () => problem(500, "internal") });
    render(<App />);
    expect(await screen.findByText(/Gagal memuat kurs/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Coba lagi" })).toBeInTheDocument();
  });
});
