import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { CHOICES, jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { maskNpwp } from "./api";
import { COMPANY_META_PATH, companyMeta } from "./metaFixtures";

const C1 = {
  id: "0192a000-0000-7000-8000-000000000001",
  version: 3,
  code: "PT1",
  legal_name: "PT Satu",
  npwp: "012345678901234",
  address: "Jl. A",
  logo_key: null,
  functional_currency: "IDR",
  timezone: "Asia/Jakarta",
  default_language: "id",
  fiscal_year_start_month: 1,
  settings: {},
  created_at: "2026-12-01T03:00:00Z",
  updated_at: "2026-12-01T03:00:00Z",
};
const LIST = "GET /api/v1/org/companies";
const POST = "POST /api/v1/org/companies";
const PATCH = `PATCH /api/v1/org/companies/${C1.id}`;

function setup(handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()),
    [LIST]: () => jsonResponse(200, { items: [C1], page: 1, page_size: 50, has_more: false }),
    [`GET /api/v1/org/companies/${C1.id}`]: () => jsonResponse(200, C1),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/org/companies");
  return f;
}
const fillCreate = () => {
  const form = within(screen.getByRole("region", { name: "Tambah perusahaan" }));
  fireEvent.change(form.getByLabelText(/^Kode/), { target: { value: "PT2" } });
  fireEvent.change(form.getByLabelText(/^Nama legal/), { target: { value: "PT Dua" } });
  fireEvent.change(form.getByLabelText(/^NPWP/), { target: { value: "01.234.567.8-901.234" } });
  fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
};

beforeEach(() => localStorage.clear());

describe("Halaman perusahaan", () => {
  it("maskNpwp menyisakan 4 digit terakhir", () => {
    expect(maskNpwp("012345678901234")).toBe("***********1234");
    expect(maskNpwp(null)).toBe("");
  });

  it("daftar menyamarkan NPWP dan lolos axe", async () => {
    setup();
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Perusahaan" })).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: "PT Satu" })).toBeInTheDocument();
    expect(screen.getByText("***********1234")).toBeInTheDocument();
    expect(screen.queryByText("012345678901234")).toBeNull();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("buat company mengirim POST dan memuat ulang daftar", async () => {
    const f = setup({ [POST]: () => jsonResponse(201, { ...C1, code: "PT2" }) });
    render(<App />);
    await screen.findByText("PT Satu");
    await screen.findByRole("region", { name: "Tambah perusahaan" });
    fillCreate();
    expect(await screen.findByText("Perusahaan disimpan.")).toBeInTheDocument();
    const post = f.calls.find((c) => c.key === POST);
    expect(post?.body).toEqual({
      code: "PT2",
      legal_name: "PT Dua",
      npwp: "01.234.567.8-901.234",
      functional_currency: "IDR",
      timezone: "Asia/Jakarta",
      default_language: "id",
      fiscal_year_start_month: 1,
    });
    expect(f.calls.filter((c) => c.key === LIST).length).toBeGreaterThanOrEqual(2);
    expect(f.calls.filter((c) => c.key === CHOICES).length).toBeGreaterThanOrEqual(2); // pemilih di bilah atas ikut disegarkan
  });

  it("422 per field ditampilkan di field terkait", async () => {
    setup({
      [POST]: () =>
        jsonResponse(422, { code: "request.invalid", title: "x", errors: [{ loc: ["body", "npwp"], msg: "bad", type: "value_error" }] }, "application/problem+json"),
    });
    render(<App />);
    await screen.findByText("PT Satu");
    await screen.findByRole("region", { name: "Tambah perusahaan" });
    fillCreate();
    expect(await screen.findByText("Nilai tidak valid.")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Tambah perusahaan" })).getByLabelText(/^NPWP/)).toHaveAttribute("aria-invalid", "true");
  });

  it("403 dan 409 pada simpan ditampilkan sebagai pesan umum", async () => {
    setup({ [POST]: () => problem(403, "permission.denied") });
    const first = render(<App />);
    await screen.findByText("PT Satu");
    await screen.findByRole("region", { name: "Tambah perusahaan" });
    fillCreate();
    expect(await screen.findByText("Anda tidak memiliki izin untuk menyimpan perusahaan.")).toBeInTheDocument();
    first.unmount();
    setup({ [POST]: () => problem(409, "org.code_conflict") });
    render(<App />);
    await screen.findByText("PT Satu");
    await screen.findByRole("region", { name: "Tambah perusahaan" });
    fillCreate();
    expect(await screen.findByText(/Kode ini sudah digunakan/)).toBeInTheDocument();
  });

  it("ubah company mengirim PATCH berisi field yang berubah dengan If-Match", async () => {
    let ifMatch: string | null = null;
    const f = setup({
      [PATCH]: (r) => {
        ifMatch = r.headers.get("if-match");
        return jsonResponse(200, { ...C1, version: 4, legal_name: "PT Satu Baru" });
      },
    });
    render(<App />);
    await screen.findByText("PT Satu");
    fireEvent.click(await screen.findByRole("button", { name: "Ubah PT Satu" }));
    const form = screen.getByRole("region", { name: "Ubah perusahaan" });
    await within(form).findByDisplayValue("PT Satu");
    const npwp = within(form).getByLabelText(/^NPWP/);
    expect(npwp).toHaveValue("");
    expect(npwp).toHaveAccessibleDescription("Kosongkan agar NPWP tidak berubah.");
    expect(screen.queryByDisplayValue(/012345678901234/)).toBeNull();
    fireEvent.change(within(form).getByLabelText(/^Nama legal/), { target: { value: "PT Satu Baru" } });
    fireEvent.click(within(form).getByRole("button", { name: "Simpan" }));
    expect(await screen.findByText("Perusahaan disimpan.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === PATCH)?.body).toEqual({ legal_name: "PT Satu Baru" });
    expect(ifMatch).toBe('"3"');
  });

  it("isian wajib yang punya default tidak boleh dikosongkan; bulan fiskal dikirim sebagai angka", async () => {
    const f = setup({ [PATCH]: () => jsonResponse(200, { ...C1, version: 4 }) });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Ubah PT Satu" }));
    const form = within(screen.getByRole("region", { name: "Ubah perusahaan" }));
    const currency = await form.findByDisplayValue("IDR");
    fireEvent.change(currency, { target: { value: "" } });
    fireEvent.change(form.getByLabelText(/^Awal tahun fiskal/), { target: { value: "4" } });
    fireEvent.click(form.getByRole("button", { name: "Simpan" }));
    expect(currency).toHaveAttribute("aria-invalid", "true");
    expect(f.calls.some((c) => c.key === PATCH)).toBe(false);
    fireEvent.change(currency, { target: { value: "IDR" } });
    fireEvent.click(form.getByRole("button", { name: "Simpan" }));
    await screen.findByText("Perusahaan disimpan.");
    expect(f.calls.find((c) => c.key === PATCH)?.body).toEqual({ fiscal_year_start_month: 4 });
  });

  it("hapus company: DELETE ber-If-Match lalu daftar dimuat ulang", async () => {
    const C2 = { ...C1, id: "0192a000-0000-7000-8000-000000000002", code: "PT2", legal_name: "PT Dua" };
    let deleted = false;
    const f = setup({
      [LIST]: () => {
        return jsonResponse(200, { items: deleted ? [C2] : [C1, C2], page: 1, page_size: 50, has_more: false });
      },
      [`DELETE /api/v1/org/companies/${C1.id}`]: (r) => {
        expect(r.headers.get("if-match")).toBe("3");
        deleted = true;
        return new Response(null, { status: 204 });
      },
    });
    render(<App />);
    await screen.findByRole("cell", { name: "PT Satu" });
    fireEvent.click(screen.getByRole("button", { name: "Hapus PT1" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus" }));
    await waitFor(() => expect(screen.queryByRole("cell", { name: "PT Satu" })).toBeNull());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByRole("cell", { name: "PT Dua" })).toBeInTheDocument();
    expect(f.calls.some((c) => c.key === `DELETE /api/v1/org/companies/${C1.id}`)).toBe(true);
  });

  it("403 pada daftar", async () => {
    setup({ [LIST]: () => problem(403, "permission.denied") });
    render(<App />);
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat perusahaan.")).toBeInTheDocument();
  });
});
