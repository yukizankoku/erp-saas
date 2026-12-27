import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { COMPANY_META_PATH, companyMeta } from "./metaFixtures";

const ID = "0192a000-0000-7000-8000-000000000001";
const C1 = {
  id: ID,
  version: 3,
  code: "PT1",
  legal_name: "PT Satu",
  npwp: null,
  address: "",
  logo_key: null as string | null,
  functional_currency: "IDR",
  timezone: "Asia/Jakarta",
  default_language: "id",
  fiscal_year_start_month: 1,
  settings: {},
  created_at: "2026-12-01T03:00:00Z",
  updated_at: "2026-12-01T03:00:00Z",
};
const KEY = `t/x/logos/${ID}/a.png`;
const PATCH = `PATCH /api/v1/org/companies/${ID}`;
const UPLOAD = `POST /api/v1/org/companies/${ID}/logo/upload-url`;
const DOWNLOAD = `GET /api/v1/org/companies/${ID}/logo/download-url`;

const puts: { url: string; type: string | null }[] = [];

function setup(company = C1, handlers: Record<string, (r: Request) => Response> = {}, putStatus = 200) {
  const api = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [COMPANY_META_PATH]: () => jsonResponse(200, companyMeta()),
    "GET /api/v1/org/companies": () => jsonResponse(200, { items: [company], page: 1, page_size: 50, has_more: false }),
    [`GET /api/v1/org/companies/${ID}`]: () => jsonResponse(200, company),
    [UPLOAD]: () => jsonResponse(200, { logo_key: KEY, upload: { url: "/_storage/put?sig=1", method: "PUT", headers: { "Content-Type": "image/png" }, expires_at: C1.created_at } }),
    [DOWNLOAD]: () => jsonResponse(200, { url: "/_storage/get?sig=2", expires_at: C1.created_at }),
    [PATCH]: () => jsonResponse(200, { ...company, version: 4, logo_key: company.logo_key ? null : KEY }),
    ...handlers,
  });
  // PUT biner ke storage ditangani terpisah (mockApi hanya memahami body JSON).
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    if (typeof input === "string" && input.startsWith("/_storage/")) {
      puts.push({ url: input, type: new Headers(init?.headers).get("content-type") });
      return Promise.resolve(new Response(null, { status: putStatus }));
    }
    return api(input, init);
  });
  window.history.pushState(null, "", "/org/companies");
  return api;
}

async function openEdit() {
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Ubah PT Satu" }));
  return screen.findByLabelText("Pilih berkas logo");
}
const pick = (input: HTMLElement, type: string, size = 10) => fireEvent.change(input, { target: { files: [new File([new Uint8Array(size)], "logo", { type })] } });

beforeEach(() => {
  localStorage.clear();
  puts.length = 0;
});

describe("Logo perusahaan", () => {
  it("unggah: minta URL, PUT berkas, PATCH logo_key dengan If-Match, lalu pratinjau", async () => {
    let ifMatch: string | null = null;
    const api = setup(C1, {
      [PATCH]: (r) => {
        ifMatch = r.headers.get("if-match");
        return jsonResponse(200, { ...C1, version: 4, logo_key: KEY });
      },
    });
    pick(await openEdit(), "image/png");
    expect(await screen.findByRole("img", { name: "Logo PT Satu" })).toHaveAttribute("src", "/_storage/get?sig=2");
    expect(screen.getByText("Logo disimpan.")).toBeInTheDocument();
    expect(api.calls.find((c) => c.key === UPLOAD)?.body).toEqual({ content_type: "image/png", size: 10 });
    expect(puts).toEqual([{ url: "/_storage/put?sig=1", type: "image/png" }]);
    expect(api.calls.find((c) => c.key === PATCH)?.body).toEqual({ logo_key: KEY });
    expect(ifMatch).toBe("3");
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("menolak tipe dan ukuran di klien tanpa memanggil API", async () => {
    const api = setup();
    const input = await openEdit();
    pick(input, "image/svg+xml");
    expect(await screen.findByText("Gunakan gambar PNG, JPEG, atau WebP.")).toBeInTheDocument();
    pick(input, "image/png", 1024 * 1024 + 1);
    expect(await screen.findByText("Ukuran logo harus antara 1 byte dan 1 MB.")).toBeInTheDocument();
    expect(api.calls.some((c) => c.key === UPLOAD)).toBe(false);
  });

  it("PUT gagal: tidak ada PATCH", async () => {
    const api = setup(C1, {}, 500);
    pick(await openEdit(), "image/png");
    expect(await screen.findByText("Gagal mengunggah logo. Coba lagi.")).toBeInTheDocument();
    expect(api.calls.some((c) => c.key === PATCH)).toBe(false);
  });

  it("error backend saat PATCH ditampilkan", async () => {
    setup(C1, { [PATCH]: () => problem(422, "org.logo_type_not_allowed") });
    pick(await openEdit(), "image/png");
    expect(await screen.findByText("Logo harus berupa gambar PNG, JPEG, atau WebP.")).toBeInTheDocument();
  });

  it("konflik If-Match: pesan tampil, percobaan ulang memakai versi baru", async () => {
    const sent: (string | null)[] = [];
    const fresh = { ...C1, version: 7, legal_name: "PT Satu Baru" };
    const api = setup(C1, {
      [`GET /api/v1/org/companies/${ID}`]: () => jsonResponse(200, sent.length ? fresh : C1),
      [PATCH]: (r) => {
        sent.push(r.headers.get("if-match"));
        return sent.length === 1 ? problem(409, "record.version_conflict") : jsonResponse(200, { ...fresh, version: 8, logo_key: KEY });
      },
    });
    const input = await openEdit();
    pick(input, "image/png");
    expect(await screen.findByText(/Data telah diubah oleh pengguna lain/)).toBeInTheDocument();
    // Field yang tak disentuh ikut nilai terbaru.
    expect(await screen.findByDisplayValue("PT Satu Baru")).toBeInTheDocument();
    pick(input, "image/png");
    expect(await screen.findByText("Logo disimpan.")).toBeInTheDocument();
    expect(sent).toEqual(["3", "7"]);
    expect(api.calls.filter((c) => c.key === UPLOAD)).toHaveLength(2);
  });

  it("berkas 0 byte ditolak", async () => {
    const api = setup();
    pick(await openEdit(), "image/png", 0);
    expect(await screen.findByText("Ukuran logo harus antara 1 byte dan 1 MB.")).toBeInTheDocument();
    expect(api.calls.some((c) => c.key === UPLOAD)).toBe(false);
  });

  it("403 saat minta URL unggah: tanpa PUT maupun PATCH", async () => {
    const api = setup(C1, { [UPLOAD]: () => problem(403, "permission.denied") });
    pick(await openEdit(), "image/png");
    expect(await screen.findByText("Anda tidak memiliki izin untuk menyimpan perusahaan.")).toBeInTheDocument();
    expect(puts).toEqual([]);
    expect(api.calls.some((c) => c.key === PATCH)).toBe(false);
  });

  it("hapus logo mengirim logo_key null", async () => {
    const api = setup({ ...C1, logo_key: KEY });
    await openEdit();
    fireEvent.click(screen.getByRole("button", { name: "Hapus logo" }));
    expect(await screen.findByText("Logo dihapus.")).toBeInTheDocument();
    expect(api.calls.find((c) => c.key === PATCH)?.body).toEqual({ logo_key: null });
    expect(screen.queryByRole("img", { name: "Logo PT Satu" })).toBeNull();
  });
});
