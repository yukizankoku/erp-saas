import { ApiError } from "@erp/api-client";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { createNumberingApi } from "./api";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";

const C1 = "0192a000-0000-7000-8000-000000000001";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const S1 = "0192a000-0000-7000-8000-0000000000e1";
const API = "/api/v1/numbering/series";
const PREVIEW = "POST /api/v1/numbering/preview";
const SERIES = {
  id: S1,
  company_id: C1,
  branch_id: null,
  doc_type: "sales.invoice",
  pattern: "INV/{SEQ:4}",
  reset_period: "never",
  gapless: true,
  device_id: null,
  active: true,
  version: 3,
};
const page = (items: unknown[], has_more = false) => jsonResponse(200, { items, page: 1, page_size: 50, has_more });
const invalid = (loc: string[]) =>
  jsonResponse(422, { code: "request.invalid", title: "x", errors: [{ loc, msg: "bad", type: "value_error" }] }, "application/problem+json");

type Handlers = Record<string, (r: Request) => Response | Promise<Response>>;

function setup(handlers: Handlers = {}) {
  const seen: { key: string; company: string | null; ifMatch: string | null; search: string }[] = [];
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => page([{ id: C1, code: "C1", legal_name: "PT Alfa" }]),
    "GET /api/v1/org/branches": () => page([{ id: B1, code: "JKT", name: "Jakarta", company_id: C1 }]),
    [`GET ${API}`]: () => page([SERIES]),
    [PREVIEW]: () => jsonResponse(200, { sample: "INV/0001" }),
    ...handlers,
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
      const url = new URL(req.url);
      seen.push({ key: `${req.method} ${url.pathname}`, company: req.headers.get("x-company-id"), ifMatch: req.headers.get("if-match"), search: url.search });
      return f(input, init);
    }),
  );
  window.history.pushState(null, "", "/settings/numbering");
  const view = render(<App />);
  return Object.assign(f, { seen, view });
}

const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const EDIT = "Ubah sales.invoice Semua cabang (tingkat perusahaan)";
const OFF = "Nonaktifkan sales.invoice Semua cabang (tingkat perusahaan)";
const ready = () => screen.findByRole("button", { name: EDIT });
const fillCreate = (pattern = "INV/{SEQ:4}") => {
  type("Jenis dokumen", "sales.order");
  type("Pola nomor", pattern);
};

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Penomoran: daftar", () => {
  it("menampilkan seri company aktif, perangkat bila ada, dan lolos axe", async () => {
    const f = setup({ [`GET ${API}`]: () => page([{ ...SERIES, device_id: "pos-7" }]) });
    await ready();
    const row = screen.getByRole("cell", { name: /sales\.invoice/ }).closest("tr") as HTMLElement;
    expect(within(row).getByText("Perangkat: pos-7")).toBeInTheDocument();
    expect(within(row).getByText("C1")).toHaveAttribute("title", "C1 — PT Alfa");
    expect(within(row).getByText("Aktif")).toBeInTheDocument();
    const list = f.seen.find((s) => s.key === `GET ${API}`);
    expect(list?.company).toBe(C1);
    expect(new URLSearchParams(list?.search).get("company_id")).toBe(C1);
    expect(screen.queryByLabelText(/perangkat/i)).not.toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("mengirim filter cabang, status, jenis dokumen; jenis tak lengkap tidak dikirim; muat lebih banyak", async () => {
    const f = setup({ [`GET ${API}`]: () => page([SERIES], true) });
    await ready();
    type("Saring jenis dokumen", "Sales");
    type("Saring cabang", B1);
    type("Status", "inactive");
    const last = () => new URLSearchParams(f.seen.filter((s) => s.key === `GET ${API}`).at(-1)?.search);
    await waitFor(() => expect(last().get("active")).toBe("false"));
    expect(last().get("branch_id")).toBe(B1);
    await new Promise((r) => setTimeout(r, 400));
    expect(last().has("doc_type")).toBe(false);
    expect(screen.getByText(/saringan ini belum dipakai/)).toBeInTheDocument();
    type("Saring jenis dokumen", "sales.invoice");
    await waitFor(() => expect(last().get("doc_type")).toBe("sales.invoice"));
    expect(screen.queryByText(/saringan ini belum dipakai/)).not.toBeInTheDocument();
    click("Muat lagi");
    await waitFor(() => expect(last().get("page")).toBe("2"));
  });

  it("kosong, 403, dan error dengan coba lagi", async () => {
    let f = setup({ [`GET ${API}`]: () => page([]) });
    expect(await screen.findByText("Belum ada seri penomoran yang dapat Anda lihat.")).toBeInTheDocument();
    f.view.unmount();
    f = setup({ [`GET ${API}`]: () => problem(403, "permission.denied") });
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat penomoran dokumen.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Simpan" })).not.toBeInTheDocument();
    f.view.unmount();
    let n = 0;
    setup({ [`GET ${API}`]: () => (n++ === 0 ? problem(500, "x") : page([SERIES])) });
    expect(await screen.findByText("Gagal memuat seri penomoran.")).toBeInTheDocument();
    click("Coba lagi");
    await ready();
  });

  it("tanpa izin configure: hanya-baca, tanpa aksi tulis", async () => {
    setup({ [PREVIEW]: () => problem(403, "permission.denied") });
    expect(await screen.findByText(/Anda hanya dapat melihat/)).toBeInTheDocument();
    expect(await screen.findByRole("cell", { name: "sales.invoice" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: EDIT })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: OFF })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Tambah seri" })).not.toBeInTheDocument();
  });

  it("uji izin gagal (500): aksi tulis disembunyikan sampai coba lagi berhasil", async () => {
    let n = 0;
    setup({ [PREVIEW]: () => (n++ === 0 ? problem(500, "x") : jsonResponse(200, { sample: "1" })) });
    expect(await screen.findByText(/Tidak bisa memeriksa izin/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: EDIT })).not.toBeInTheDocument();
    click("Coba lagi");
    await ready();
  });
});

describe("Penomoran: buat", () => {
  it("mengirim body lengkap tanpa device_id lalu memuat ulang", async () => {
    const f = setup({ [`POST ${API}`]: () => jsonResponse(201, SERIES) });
    await ready();
    fillCreate();
    type("Cabang", B1);
    click("Simpan");
    expect(await screen.findByText("Seri disimpan.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === `POST ${API}`)?.body).toEqual({
      company_id: C1,
      branch_id: B1,
      doc_type: "sales.order",
      pattern: "INV/{SEQ:4}",
      reset_period: "never",
      gapless: true,
      active: true,
    });
    expect(f.calls.filter((c) => c.key === `GET ${API}`).length).toBe(2);
  });

  it("menyarankan jenis dokumen yang dikenal aplikasi", async () => {
    setup({ "GET /api/v1/numbering/doc-types": () => jsonResponse(200, { items: ["org.branch"] }) });
    await ready();
    const input = screen.getByLabelText("Jenis dokumen");
    await waitFor(() => expect(document.querySelector(`#${input.getAttribute("list")} option`)).toHaveValue("org.branch"));
    expect(document.querySelector("#num-doc-types option")).toHaveTextContent("Cabang");
  });

  it("validasi lokal: jenis dokumen dan token reset; tidak ada POST", async () => {
    const f = setup();
    await ready();
    type("Jenis dokumen", "Bad Type");
    type("Pola nomor", "{YYYY}/{SEQ}");
    type("Periode reset", "monthly");
    click("Simpan");
    expect(screen.getByText(/Isi jenis dokumen dengan format/)).toBeInTheDocument();
    expect(screen.getByText(/Reset bulanan butuh token tahun/)).toBeInTheDocument();
    expect(screen.getByLabelText("Pola nomor")).toHaveAttribute("aria-invalid", "true");
    expect(f.calls.some((c) => c.key === `POST ${API}`)).toBe(false);
  });

  it.each([
    ["duplikat", () => problem(409, "numbering.series_exists"), "Jenis dokumen", /Sudah ada seri aktif/],
    ["pola", () => problem(422, "numbering.invalid_pattern"), "Pola nomor", /Pola atau tipe dokumen penomoran tidak valid/],
    ["pola berulang", () => problem(409, "numbering.pattern_reused"), "Pola nomor", /Ganti awalan pola/],
    ["referensi", () => problem(422, "record.reference_invalid"), "Cabang", /Data yang dirujuk tidak ditemukan/],
    ["field", () => invalid(["body", "pattern"]), "Pola nomor", "Nilai tidak valid."],
  ])("error server %s dipetakan ke field", async (_, respond, label, message) => {
    setup({ [`POST ${API}`]: respond });
    await ready();
    fillCreate();
    type("Cabang", B1);
    click("Simpan");
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByLabelText(label)).toHaveAttribute("aria-invalid", "true");
  });

  it("403 scope.denied pada seri tingkat perusahaan dijelaskan", async () => {
    setup({ [`POST ${API}`]: () => problem(403, "scope.denied") });
    await ready();
    fillCreate();
    click("Simpan");
    expect(await screen.findByText(/dibatasi per cabang/)).toBeInTheDocument();
  });
});

describe("Penomoran: ubah dan aktif/nonaktif", () => {
  const PATCH = `PATCH ${API}/${S1}`;

  it("hanya field yang berubah, dengan If-Match; field tetap tidak bisa diubah", async () => {
    const f = setup({ [PATCH]: () => jsonResponse(200, { ...SERIES, pattern: "A/{SEQ}", version: 4 }) });
    await ready();
    click(EDIT);
    expect(screen.queryByLabelText("Jenis dokumen")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Cabang")).not.toBeInTheDocument();
    type("Pola nomor", "A/{SEQ}");
    click("Simpan");
    expect(await screen.findByText("Seri disimpan.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === PATCH)?.body).toEqual({ pattern: "A/{SEQ}" });
    expect(f.seen.find((s) => s.key === PATCH)).toMatchObject({ ifMatch: '"3"', company: C1 });
    expect(screen.getByRole("cell", { name: "A/{SEQ}" })).toBeInTheDocument();
  });

  it("aktivasi yang bentrok dengan seri aktif lain dijelaskan di form ubah", async () => {
    setup({ [PATCH]: () => problem(409, "numbering.series_exists") });
    await ready();
    click(EDIT);
    type("Pola nomor", "A/{SEQ}");
    click("Simpan");
    expect(await screen.findByText(/Sudah ada seri aktif/)).toBeInTheDocument();
  });

  it("konflik versi: isian dipertahankan, muat ulang menggabungkan, simpan memakai versi baru", async () => {
    let n = 0;
    const fresh = { ...SERIES, gapless: false, version: 4 };
    const f = setup({
      [PATCH]: () => (n++ === 0 ? problem(409, "record.version_conflict") : jsonResponse(200, { ...fresh, pattern: "A/{SEQ}", version: 5 })),
      [`GET ${API}/${S1}`]: () => jsonResponse(200, fresh),
    });
    await ready();
    click(EDIT);
    type("Pola nomor", "A/{SEQ}");
    click("Simpan");
    expect(await screen.findByText(/perubahan Anda belum disimpan/)).toBeInTheDocument();
    expect(screen.getByLabelText("Pola nomor")).toHaveValue("A/{SEQ}");
    expect(screen.getByRole("button", { name: "Simpan" })).toBeDisabled();
    click("Muat versi terbaru");
    expect(await screen.findByText(/Tersimpan saat ini: pola INV\/\{SEQ:4\}.*tanpa lompatan: tidak/)).toBeInTheDocument();
    expect(screen.getByLabelText("Pola nomor")).toHaveValue("A/{SEQ}");
    expect(screen.getByLabelText(/^Tanpa lompatan/)).not.toBeChecked();
    click("Simpan");
    await screen.findByText("Seri disimpan.");
    expect(f.seen.filter((s) => s.key === PATCH).map((s) => s.ifMatch)).toEqual(['"3"', '"4"']);
    expect(f.calls.filter((c) => c.key === PATCH).at(-1)?.body).toEqual({ pattern: "A/{SEQ}" });
  });

  it("isian belum disimpan: membuka seri lain meminta konfirmasi dulu", async () => {
    const other = { ...SERIES, id: `${S1.slice(0, -1)}2`, doc_type: "sales.order", pattern: "SO/{SEQ:4}" };
    setup({ [`GET ${API}`]: () => page([SERIES, other]) });
    fireEvent.click(await ready());
    type("Pola nomor", "BARU/{SEQ:4}");
    const openOther = () => click("Ubah sales.order Semua cabang (tingkat perusahaan)");
    openOther();
    fireEvent.click(await screen.findByRole("button", { name: "Lanjut mengisi" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("Pola nomor")).toHaveValue("BARU/{SEQ:4}");
    openOther();
    fireEvent.click(await screen.findByRole("button", { name: "Buang dan buka" }));
    await waitFor(() => expect(screen.getByLabelText("Pola nomor")).toHaveValue("SO/{SEQ:4}"));
    // Form baru belum diubah → langsung pindah tanpa dialog.
    fireEvent.click(await ready());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Pola nomor")).toHaveValue("INV/{SEQ:4}");
  });

  it("periode reset terkunci dijelaskan pada field-nya", async () => {
    setup({ [PATCH]: () => problem(409, "numbering.reset_period_locked") });
    await ready();
    click(EDIT);
    type("Pola nomor", "{YYYY}/{SEQ}");
    type("Periode reset", "yearly");
    click("Simpan");
    expect(await screen.findByText(/sudah pernah menerbitkan nomor/)).toBeInTheDocument();
    expect(screen.getByLabelText("Periode reset")).toHaveAttribute("aria-invalid", "true");
  });

  it("nonaktifkan dari daftar mengirim active=false dengan If-Match", async () => {
    const f = setup({ [PATCH]: () => jsonResponse(200, { ...SERIES, active: false, version: 4 }) });
    await ready();
    click(OFF);
    expect(await screen.findByRole("button", { name: /^Aktifkan sales\.invoice/ })).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === PATCH)?.body).toEqual({ active: false });
    expect(f.seen.find((s) => s.key === PATCH)?.ifMatch).toBe('"3"');
  });

  it("konflik saat nonaktifkan: pesan dan daftar dimuat ulang", async () => {
    const f = setup({ [PATCH]: () => problem(409, "record.version_conflict") });
    await ready();
    click(OFF);
    expect(await screen.findByText(/Daftar dimuat ulang/)).toBeInTheDocument();
    await waitFor(() => expect(f.seen.filter((s) => s.key === `GET ${API}`).length).toBe(2));
  });
});

describe("Penomoran: pratinjau", () => {
  const sample = () => screen.getByText("Contoh nomor:").parentElement as HTMLElement;
  /** Uji izin memakai pola `{SEQ}`; handler ini membedakannya lewat pola. */
  const byPattern = (map: Record<string, () => Response | Promise<Response>>) => async (req: Request) => {
    const { pattern } = (await req.json()) as { pattern: string };
    return map[pattern]?.() ?? jsonResponse(200, { sample: `S:${pattern}` });
  };

  it("di-debounce dan mengabaikan respons basi", async () => {
    let release: (r: Response) => void = () => undefined;
    const slow = new Promise<Response>((r) => (release = r));
    const f = setup({ [PREVIEW]: byPattern({ "OLD{SEQ}": () => slow }) });
    await ready();
    const before = f.calls.filter((c) => c.key === PREVIEW).length;
    type("Pola nomor", "OL{SEQ}");
    type("Pola nomor", "OLD{SEQ}");
    await waitFor(() => expect(f.calls.filter((c) => c.key === PREVIEW).length).toBe(before + 1));
    type("Pola nomor", "NEW{SEQ}");
    await waitFor(() => expect(sample()).toHaveTextContent("S:NEW{SEQ}"));
    release(jsonResponse(200, { sample: "STALE" }));
    await new Promise((r) => setTimeout(r, 50));
    expect(sample()).toHaveTextContent("S:NEW{SEQ}");
    expect(sample()).not.toHaveTextContent("STALE");
  });

  it("contoh lama tidak ditampilkan untuk input baru; error dijelaskan", async () => {
    setup({
      [PREVIEW]: byPattern({
        "{BRANCH}{SEQ}": () => problem(422, "numbering.context_invalid"),
        "x": () => problem(422, "numbering.invalid_pattern"),
      }),
    });
    await ready();
    type("Pola nomor", "A{SEQ}");
    await waitFor(() => expect(sample()).toHaveTextContent("S:A{SEQ}"));
    type("Pola nomor", "{BRANCH}{SEQ}");
    expect(sample()).toHaveTextContent("Memuat");
    await waitFor(() => expect(sample()).toHaveTextContent("Pilih cabang untuk melihat contoh"));
    type("Pola nomor", "x");
    await waitFor(() => expect(sample()).toHaveTextContent("Pola atau tipe dokumen penomoran tidak valid."));
  });
});

it("canConfigure: plan.read_only berarti izin ada; penolakan izin tetap hanya-baca", async () => {
  const api = (code: string) =>
    createNumberingApi({ POST: () => Promise.reject(new ApiError({ status: 403, code })) } as unknown as Parameters<typeof createNumberingApi>[0]);
  expect(await api("plan.read_only").canConfigure("c")).toBe(true);
  expect(await api("permission.denied").canConfigure("c")).toBe(false);
});
