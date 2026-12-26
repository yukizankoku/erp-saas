import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";

const RID = "0192a000-0000-7000-8000-0000000000aa";
const USER = "0192a000-0000-7000-8000-0000000000bb";
const base = {
  id: RID,
  document_type: "sales.order",
  document_id: "0192a000-0000-7000-8000-0000000000cc",
  company_id: null,
  status: "pending",
  current_level: 2,
  level_count: 3,
  submitted_by: USER,
  submitted_at: "2026-12-01T03:00:00Z",
  decided_at: null,
  context_snapshot: {},
  levels: [],
};
const ITEM = { ...base, document_label: "SO-0001", link: "/sales/orders/1", submitted_by_name: "Budi Santoso" };
const DETAIL = {
  ...base,
  submitted_by_name: "Budi Santoso",
  actions: [{ id: "a1", request_id: RID, level_no: 1, action: "approve", actor_user_id: USER, actor_name: "Siti Aminah", comment: "Oke level 1", created_at: "2026-12-02T03:00:00Z" }],
};
const RESULT = { request_id: RID, request_status: "pending", current_level: 3, document_status: "pending", replayed: false };
const INBOX = "GET /api/v1/approval/inbox";
const DET = `GET /api/v1/approval/requests/${RID}`;
const act = (a: string) => `POST /api/v1/approval/requests/${RID}/${a}`;

function setup(handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [INBOX]: () => jsonResponse(200, { items: [ITEM], page: 1, page_size: 25, has_more: false }),
    [DET]: () => jsonResponse(200, DETAIL),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", `/approvals?id=${RID}`);
  return f;
}
const count = (f: ReturnType<typeof mockApi>, key: string) => f.calls.filter((c) => c.key === key).length;

beforeEach(() => localStorage.clear());

describe("Inbox approval", () => {
  it("menampilkan daftar & detail tanpa pelanggaran axe", async () => {
    setup();
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Persetujuan" })).toBeInTheDocument();
    expect((await screen.findAllByText("SO-0001")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Budi Santoso").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Jenjang 2 dari 3").length).toBeGreaterThan(0);
    expect(await screen.findByText("Oke level 1")).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("detail menampilkan nama pengaju dan nama aktor, fallback UUID pendek", async () => {
    setup({
      [DET]: () =>
        jsonResponse(200, {
          ...DETAIL,
          submitted_by_name: null,
          actions: [
            DETAIL.actions[0],
            { ...DETAIL.actions[0], id: "a2", actor_user_id: "0192a000-0000-7000-8000-0000000000dd", actor_name: null, comment: null },
          ],
        }),
    });
    render(<App />);
    expect(await screen.findByText("Siti Aminah")).toBeInTheDocument();
    expect(screen.getAllByText("0192a000").length).toBeGreaterThanOrEqual(2);
  });

  it("filter jenis dokumen mengirim document_type ke inbox", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.change(screen.getByLabelText("Jenis dokumen"), { target: { value: " sales.order " } });
    fireEvent.click(screen.getByRole("button", { name: "Terapkan" }));
    await waitFor(() => expect(f.calls.some((c) => c.key === INBOX && c.search.includes("document_type=sales.order"))).toBe(true));
    expect(f.calls.filter((c) => c.key === INBOX)[0].search).not.toContain("document_type");
  });

  it("filter berupa select dari jenis dokumen alur; hasil kosong menampilkan pesan khusus + hapus filter", async () => {
    const flow = (document_type: string) => ({ id: document_type, document_type, name: document_type, company_id: null, is_active: true });
    const f = setup({
      "GET /api/v1/approval/flows": () => jsonResponse(200, { items: [flow("sales.order"), flow("purchasing.po"), flow("sales.order")], page: 1, page_size: 50, has_more: false }),
      [INBOX]: (r) =>
        new URL(r.url).searchParams.get("document_type") === "purchasing.po"
          ? jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false })
          : jsonResponse(200, { items: [ITEM], page: 1, page_size: 25, has_more: false }),
    });
    render(<App />);
    await screen.findByText("Oke level 1");
    const select = await screen.findByRole("combobox", { name: "Jenis dokumen" });
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["Semua jenis", "purchasing.po", "sales.order"]);
    fireEvent.change(select, { target: { value: "purchasing.po" } });
    expect(await screen.findByText("Tidak ada permintaan untuk jenis dokumen ini.")).toBeInTheDocument();
    expect(screen.queryByText("Tidak ada dokumen yang menunggu persetujuan Anda.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hapus filter" }));
    await waitFor(() => expect(screen.queryByText("Tidak ada permintaan untuk jenis dokumen ini.")).not.toBeInTheDocument());
    expect((select as HTMLSelectElement).value).toBe("");
    expect(f.calls.filter((c) => c.key === INBOX).at(-1)?.search).not.toContain("document_type");
  });

  it("inbox kosong tanpa filter tetap memakai pesan umum", async () => {
    setup({ [INBOX]: () => jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false }) });
    render(<App />);
    expect(await screen.findByText("Tidak ada dokumen yang menunggu persetujuan Anda.")).toBeInTheDocument();
  });

  it("setujui mengirim expected_level dan Idempotency-Key, lalu memuat ulang", async () => {
    let key: string | null = null;
    const f = setup({
      [act("approve")]: (r) => {
        key = r.headers.get("idempotency-key");
        return jsonResponse(200, RESULT);
      },
    });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.click(screen.getByRole("button", { name: "Setujui" }));
    expect(await screen.findByText("Permintaan disetujui.")).toBeInTheDocument();
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
    expect(f.calls.find((c) => c.key === act("approve"))?.body).toMatchObject({ expected_level: 2 });
    expect(count(f, INBOX)).toBe(2);
  });

  it("tolak tanpa alasan diblok inline dan tidak memanggil API", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.click(screen.getByRole("button", { name: "Tolak" }));
    expect(await screen.findByText("Alasan wajib diisi (minimal 3 karakter).")).toBeInTheDocument();
    expect(screen.getByLabelText("Alasan / komentar")).toHaveAttribute("aria-invalid", "true");
    expect(count(f, act("reject"))).toBe(0);
    fireEvent.change(screen.getByLabelText("Alasan / komentar"), { target: { value: "Harga tidak sesuai" } });
    fireEvent.click(screen.getByRole("button", { name: "Tolak" }));
    await waitFor(() => expect(count(f, act("reject"))).toBe(1));
    expect(f.calls.find((c) => c.key === act("reject"))?.body).toEqual({ expected_level: 2, reason: "Harga tidak sesuai" });
  });

  it("kembalikan mengirim alasan, expected_level & Idempotency-Key", async () => {
    let key: string | null = null;
    const f = setup({
      [act("return")]: (r) => {
        key = r.headers.get("idempotency-key");
        return jsonResponse(200, RESULT);
      },
    });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.change(screen.getByLabelText("Alasan / komentar"), { target: { value: "Lengkapi lampiran" } });
    fireEvent.click(screen.getByRole("button", { name: "Kembalikan" }));
    expect(await screen.findByText("Permintaan dikembalikan untuk revisi.")).toBeInTheDocument();
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
    expect(f.calls.find((c) => c.key === act("return"))?.body).toEqual({ expected_level: 2, reason: "Lengkapi lampiran" });
  });

  it("403 pada komentar tidak menyembunyikan tombol keputusan", async () => {
    setup({ [act("comment")]: () => problem(403, "approval.not_approver") });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.change(screen.getByLabelText("Alasan / komentar"), { target: { value: "Catatan" } });
    fireEvent.click(screen.getByRole("button", { name: "Kirim komentar" }));
    expect(await screen.findByText(/bukan approver sah/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Setujui" })).toBeInTheDocument();
  });

  it("409 memuat ulang detail & inbox dengan pesan", async () => {
    const f = setup({ [act("approve")]: () => problem(409, "approval.stale_level") });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.click(screen.getByRole("button", { name: "Setujui" }));
    const alert = await screen.findByText(/Permintaan sudah berubah/);
    expect(alert).toBeInTheDocument();
    await waitFor(() => expect(count(f, DET)).toBe(2));
    expect(count(f, INBOX)).toBe(2);
  });

  it("403 aksi menyembunyikan tombol keputusan", async () => {
    setup({ [act("approve")]: () => problem(403, "approval.not_approver") });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.click(screen.getByRole("button", { name: "Setujui" }));
    expect(await screen.findByText(/bukan approver sah/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Setujui" })).toBeNull();
    expect(within(document.body).getByRole("button", { name: "Kirim komentar" })).toBeInTheDocument();
  });

  it("tenant baca-saja: pesan paket, bukan pesan izin, dan tombol tetap ada", async () => {
    setup({ [act("approve")]: () => problem(403, "plan.read_only") });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.click(screen.getByRole("button", { name: "Setujui" }));
    expect(await screen.findByText(/Langganan tidak aktif sehingga data hanya dapat dibaca/)).toBeInTheDocument();
    expect(screen.queryByText(/bukan approver sah/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Setujui" })).toBeInTheDocument();
  });
});
