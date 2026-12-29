import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";

const B1 = {
  model: "branches",
  id: "0192a000-0000-7000-8000-000000000001",
  label: "JKT",
  deleted_at: "2026-12-01T03:00:00Z",
  deleted_by: "11111111-1111-1111-1111-111111111111",
  company_id: "0192a000-0000-7000-8000-0000000000c1",
  purge_at: "2026-12-31T03:00:00Z",
};
const C1 = { ...B1, model: "companies", id: "0192a000-0000-7000-8000-000000000002", label: "<b>PT X</b>", purge_at: null };
const LIST = "GET /api/v1/recycle-bin";
const RESTORE = `POST /api/v1/recycle-bin/branches/${B1.id}/restore`;

function setup(handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [LIST]: () => jsonResponse(200, { items: [B1, C1], page: 1, page_size: 50, has_more: false, models: ["branches", "companies", "contacts"] }),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/recycle-bin");
  return f;
}

beforeEach(() => localStorage.clear());

describe("Recycle Bin", () => {
  it("menampilkan tabel (teks di-escape, waktu zona user) tanpa pelanggaran axe", async () => {
    setup();
    const { container } = render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Recycle Bin" })).toBeInTheDocument();
    expect(await screen.findByText("JKT")).toBeInTheDocument();
    expect(screen.getByText("<b>PT X</b>")).toBeInTheDocument();
    expect(container.querySelector("main b")).toBeNull();
    expect(screen.getByText("Tidak dihapus permanen")).toBeInTheDocument();
    expect(screen.getAllByText(/2026/).length).toBeGreaterThan(0);
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("filter model mengirim parameter model", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("JKT");
    const options = [...screen.getByLabelText<HTMLSelectElement>("Jenis data").options].map((o) => o.textContent);
    expect(options).toEqual(["Semua jenis", "Cabang", "Perusahaan", "Kontak"]); // termasuk modul hasil generate
    fireEvent.change(screen.getByLabelText("Jenis data"), { target: { value: "branches" } });
    await waitFor(() => expect(f.calls.filter((c) => c.key === LIST).length).toBe(2));
  });

  it("pulihkan: konfirmasi lalu POST restore dan daftar dimuat ulang", async () => {
    let restored = false;
    const f = setup({
      [LIST]: () => jsonResponse(200, { items: restored ? [] : [B1], page: 1, page_size: 50, has_more: false, models: ["branches", "companies", "contacts"] }),
      [RESTORE]: () => {
        restored = true;
        return jsonResponse(200, { model: "branches", id: B1.id, restored: [{ model: "branches", id: B1.id }] });
      },
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Pulihkan JKT" }));
    const dialog = await screen.findByRole("dialog");
    expect(f.calls.some((c) => c.key === RESTORE)).toBe(false); // belum dikonfirmasi
    fireEvent.click(within(dialog).getByRole("button", { name: "Pulihkan" }));
    expect(await screen.findByText("Data dipulihkan.")).toBeInTheDocument();
    expect(await screen.findByText("Recycle Bin kosong.")).toBeInTheDocument();
    expect(f.calls.filter((c) => c.key === RESTORE).length).toBe(1);
  });

  it("restore bentrok (409) menampilkan pesan dan data tetap di daftar", async () => {
    setup({
      [LIST]: () => jsonResponse(200, { items: [B1], page: 1, page_size: 50, has_more: false, models: ["branches", "companies", "contacts"] }),
      [RESTORE]: () => problem(409, "recycle.restore_conflict"),
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Pulihkan JKT" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Pulihkan" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("kodenya sudah dipakai");
    expect(screen.getByText("JKT")).toBeInTheDocument();
  });

  it("403 menampilkan pesan tanpa izin; 500 menampilkan error dengan coba lagi", async () => {
    setup({ [LIST]: () => problem(403, "permission.denied") });
    const first = render(<App />);
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat Recycle Bin.")).toBeInTheDocument();
    first.unmount();

    setup({ [LIST]: () => problem(500, "internal") });
    render(<App />);
    expect(await screen.findByText(/Gagal memuat Recycle Bin/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Coba lagi" })).toBeInTheDocument();
  });
});

describe("Recycle Bin: konkurensi & error", () => {
  it("respons basi dari filter sebelumnya diabaikan", async () => {
    let release: (() => void) | undefined;
    const slow = new Promise<void>((r) => (release = r));
    let n = 0;
    setup({
      [LIST]: (async (req: Request) => {
        const model = new URL(req.url).searchParams.get("model");
        if (model === null && n++ > 0) await slow; // panggilan "semua" kedua tertahan
        return jsonResponse(200, { items: model === "branches" ? [B1] : [C1], page: 1, page_size: 50, has_more: false, models: ["branches", "companies", "contacts"] });
      }) as unknown as (r: Request) => Response,
    });
    render(<App />);
    await screen.findByText("<b>PT X</b>");
    fireEvent.change(screen.getByLabelText("Jenis data"), { target: { value: "branches" } });
    await screen.findByText("JKT");
    fireEvent.change(screen.getByLabelText("Jenis data"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Jenis data"), { target: { value: "branches" } });
    release?.();
    await screen.findByText("JKT");
    expect(screen.queryByText("<b>PT X</b>")).toBeNull();
  });

  it("gagal muat lebih banyak tidak menyembunyikan daftar", async () => {
    let calls = 0;
    setup({
      [LIST]: () => {
        calls += 1;
        return calls === 1 ? jsonResponse(200, { items: [B1], page: 1, page_size: 50, has_more: true, models: ["branches"] }) : problem(500, "internal");
      },
    });
    render(<App />);
    await screen.findByText("JKT");
    fireEvent.click(screen.getByRole("button", { name: "Muat lebih banyak" }));
    expect(await screen.findByText(/Gagal memuat Recycle Bin/)).toBeInTheDocument();
    expect(screen.getByText("JKT")).toBeInTheDocument();
  });
});
