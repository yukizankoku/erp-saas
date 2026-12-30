import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { CHOICES, jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";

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
  document_label: "SO-0001",
  link: "/sales/orders/1",
  submitted_by_name: "Budi Santoso",
  can_decide: true,
  can_comment: true,
  cancel_as: null as string | null,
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

  it("tanpa alur yang bisa dibaca, pilihan jenis dokumen diambil dari pengajuannya; tanpa pengajuan tidak ada filter", async () => {
    setup();
    const { unmount } = render(<App />);
    await screen.findByText("Oke level 1");
    expect(within(screen.getByLabelText("Jenis dokumen")).getAllByRole("option").map((o) => o.textContent)).toEqual(["Semua jenis", "sales.order"]);
    unmount();
    setup({ [INBOX]: () => jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false }) });
    render(<App />);
    await screen.findByText("Oke level 1");
    expect(screen.queryByLabelText("Jenis dokumen")).not.toBeInTheDocument();
  });

  describe("beberapa perusahaan (#358)", () => {
    const [A, B] = ["0192a000-0000-7000-8000-0000000000a1", "0192a000-0000-7000-8000-0000000000b1"];
    const beta = { company_id: B, document_label: "SO-B", link: `/sales/orders/1?company=${B}` };
    const start = (more: Parameters<typeof setup>[0] = {}) => {
      const sent: [string, string | null][] = [];
      const track = (key: string, h: (r: Request) => Response) => (r: Request) => { sent.push([key, r.headers.get("X-Company-Id")]); return h(r); };
      const all = {
        [CHOICES]: () => jsonResponse(200, { items: [{ id: A, code: "A", legal_name: "PT Alfa" }, { id: B, code: "B", legal_name: "PT Beta" }], total: 2, page: 1, page_size: 200, groups: null }),
        [INBOX]: (r: Request) => jsonResponse(200, { items: r.headers.get("X-Company-Id") === A ? [] : [{ ...ITEM, ...beta }], page: 1, page_size: 25, has_more: false }),
        [DET]: () => jsonResponse(200, { ...DETAIL, ...beta }),
        [act("approve")]: () => jsonResponse(200, RESULT),
        ...more,
      };
      setup(Object.fromEntries(Object.entries(all).map(([k, h]) => [k, track(k, h)])));
      render(<App />);
      return sent;
    };

    it("pengajuan perusahaan lain tampil dengan nama perusahaannya dan bisa diputuskan tanpa berpindah", async () => {
      const sent = start();
      await screen.findByText("Oke level 1");
      const main = within(screen.getByRole("main"));
      expect(await screen.findByLabelText("Perusahaan", { selector: "#company-switch" })).toHaveValue(A);
      expect(await main.findByRole("columnheader", { name: "Perusahaan" })).toBeInTheDocument();
      expect(main.getByRole("cell", { name: "PT Beta" })).toBeInTheDocument();
      expect(main.getByText("PT Beta", { selector: "dd" })).toBeInTheDocument();
      fireEvent.click(main.getByRole("button", { name: "Setujui" }));
      expect(await main.findByText("Permintaan disetujui.")).toBeInTheDocument();
      expect(sent.filter(([k]) => k !== CHOICES).map(([, h]) => h).every((h) => h === null)).toBe(true);
      expect(sent.map(([k]) => k)).toContain(act("approve"));
      expect(await seriousViolations(document.body)).toEqual([]);
    });

    it("bisa disaring per perusahaan, dan filter bisa dihapus", async () => {
      const sent = start();
      await screen.findByText("Oke level 1");
      const main = within(screen.getByRole("main"));
      const pick = await main.findByLabelText("Perusahaan");
      fireEvent.change(pick, { target: { value: A } });
      expect(await main.findByText("Tidak ada pengajuan yang cocok dengan filter.")).toBeInTheDocument();
      expect(sent.filter(([k]) => k === INBOX).at(-1)![1]).toBe(A);
      fireEvent.click(main.getByRole("button", { name: "Hapus filter" }));
      expect(await main.findByRole("cell", { name: "PT Beta" })).toBeInTheDocument();
    });

    it("membuka dokumennya berpindah ke perusahaan pemiliknya", async () => {
      start();
      const link = await screen.findByRole("link", { name: "Buka dokumen" });
      const active = await screen.findByLabelText("Perusahaan", { selector: "#company-switch" });
      await waitFor(() => expect(active).toHaveValue(A));
      fireEvent.click(link, { ctrlKey: true }); // tab baru membawa perusahaannya di alamat; tab ini tetap
      expect(link).toHaveAttribute("href", `/sales/orders/1?company=${B}`);
      expect(active).toHaveValue(A);
      fireEvent.click(link);
      await waitFor(() => expect(active).toHaveValue(B));
    });

    it("memberi tahu bila hanya sebagian pengajuan yang diperiksa (#361)", async () => {
      start({ [INBOX]: () => jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false, truncated: true }) });
      expect(await screen.findByText(/^Daftar ini belum lengkap/)).toBeInTheDocument();
      expect(screen.queryByText("Tidak ada dokumen yang menunggu persetujuan Anda.")).not.toBeInTheDocument();
    });
  });

  it("detail lewat tautan memakai nama dan tautan dokumen, bukan kode", async () => {
    setup({
      [INBOX]: () => jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false }),
      [DET]: () => jsonResponse(200, { ...DETAIL, document_type: "org.branch", status: "approved", can_decide: false, document_label: "CB-01", link: "/org/branches/1" }),
    });
    render(<App />);
    expect(await screen.findByText("CB-01")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Buka dokumen" })).toHaveAttribute("href", "/org/branches/1");
  });

  it("memberi tahu penyetuju bila ada lampiran yang dihapus sejak penilaian terakhir", async () => {
    setup({ [DET]: () => jsonResponse(200, { ...DETAIL, files_deleted: 2 }) });
    render(<App />);
    const label = await screen.findByText("Lampiran", { selector: "dt" });
    expect(label.nextElementSibling).toHaveTextContent("2 berkas dihapus sejak terakhir disetujui atau pertama diajukan");
  });

  it("dokumen tanpa label memakai nama jenisnya", async () => {
    const nameless = { document_type: "org.branch", document_label: null, link: null };
    setup({
      [INBOX]: () => jsonResponse(200, { items: [{ ...ITEM, ...nameless }], page: 1, page_size: 25, has_more: false }),
      [DET]: () => jsonResponse(200, { ...DETAIL, ...nameless }),
    });
    render(<App />);
    await screen.findByText("Oke level 1");
    expect(screen.getAllByText("Cabang 0192a000")).toHaveLength(2);
    expect(document.body).not.toHaveTextContent("org.branch");
  });

  it("filter berupa select dari jenis dokumen alur; hasil kosong menampilkan pesan khusus + hapus filter", async () => {
    const flow = (document_type: string) => ({ id: document_type, document_type, name: document_type, company_id: null, is_active: true });
    const f = setup({
      "GET /api/v1/approval/flows": () => jsonResponse(200, { items: [flow("org.warehouse"), flow("org.branch"), flow("org.warehouse"), flow("sales.order")], page: 1, page_size: 50, has_more: false }),
      [INBOX]: (r) =>
        new URL(r.url).searchParams.get("document_type") === "org.branch"
          ? jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false })
          : jsonResponse(200, { items: [ITEM], page: 1, page_size: 25, has_more: false }),
    });
    render(<App />);
    await screen.findByText("Oke level 1");
    const select = await screen.findByRole("combobox", { name: "Jenis dokumen" });
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["Semua jenis", "Cabang", "Gudang", "sales.order"]);
    fireEvent.change(select, { target: { value: "org.branch" } });
    expect(await screen.findByText("Tidak ada pengajuan yang cocok dengan filter.")).toBeInTheDocument();
    expect(screen.queryByText("Tidak ada dokumen yang menunggu persetujuan Anda.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hapus filter" }));
    await waitFor(() => expect(screen.queryByText("Tidak ada pengajuan yang cocok dengan filter.")).not.toBeInTheDocument());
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

  it("setelah memutuskan tanpa izin lihat datanya: hasil tetap disebut, bukan galat", async () => {
    let decided = false;
    setup({
      [act("approve")]: () => {
        decided = true;
        return jsonResponse(200, { ...RESULT, request_status: "approved", document_status: "approved" });
      },
      [DET]: () => (decided ? problem(404, "record.not_found") : jsonResponse(200, DETAIL)),
    });
    render(<App />);
    await screen.findByText("Oke level 1");
    fireEvent.click(screen.getByRole("button", { name: "Setujui" }));
    expect(await screen.findByText(/sudah selesai dan Anda tidak berizin/)).toBeInTheDocument();
    expect(screen.getByText("Permintaan disetujui.")).toBeInTheDocument();
    expect(screen.queryByText("Gagal memuat detail permintaan.")).toBeNull();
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

  describe("pembatalan & semua yang menunggu (#16)", () => {
    const PENDING = "GET /api/v1/approval/requests";
    const CANCEL = act("cancel");
    const inbox = (can_manage: boolean) => () => jsonResponse(200, { items: [], page: 1, page_size: 25, has_more: false, can_manage });
    const manager = { ...DETAIL, can_decide: false, can_comment: false, cancel_as: "manager" };
    const start = (handlers: Record<string, (r: Request) => Response> = {}, url = `/approvals?view=all&id=${RID}`) => {
      const f = setup({
        [INBOX]: inbox(true),
        [PENDING]: () => jsonResponse(200, { items: [{ ...ITEM, has_approver: false }], page: 1, page_size: 25, has_more: false }),
        [DET]: () => jsonResponse(200, manager),
        [CANCEL]: () => jsonResponse(200, { ...RESULT, request_status: "cancelled", document_status: "draft" }),
        ...handlers,
      });
      window.history.pushState(null, "", url);
      render(<App />);
      return f;
    };
    const dialog = async () => {
      fireEvent.click(await screen.findByRole("button", { name: "Batalkan pengajuan" }));
      return within(await screen.findByRole("dialog"));
    };

    it("tanpa izin kelola alur tidak ada pilihan tampilan", async () => {
      start({ [INBOX]: inbox(false) }, "/approvals");
      expect(await screen.findByText("Tidak ada dokumen yang menunggu persetujuan Anda.")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Semua yang menunggu" })).toBeNull();
    });

    it("pengelola membuka semua yang menunggu dan melihat yang macet", async () => {
      const f = start({}, "/approvals");
      fireEvent.click(await screen.findByRole("button", { name: "Semua yang menunggu" }));
      expect(await screen.findByText("Tidak ada approver")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Semua yang menunggu" })).toHaveAttribute("aria-pressed", "true");
      fireEvent.click(screen.getByRole("button", { name: "Buka detail SO-0001" }));
      expect(await screen.findByText(/Anda pengelola alur persetujuan/)).toBeInTheDocument();
      expect(window.location.search).toBe(`?view=all&id=${RID}`);
      for (const name of ["Setujui", "Tolak", "Kembalikan", "Kirim komentar"]) expect(screen.queryByRole("button", { name })).toBeNull();
      expect(screen.queryByLabelText("Alasan / komentar")).toBeNull();
      expect(count(f, PENDING)).toBe(1);
      expect(await seriousViolations(document.body)).toEqual([]);
    });

    it("pengelola wajib memberi alasan, lalu daftar dimuat ulang", async () => {
      const f = start();
      const d = await dialog();
      expect(d.getByText(/Persetujuan SO-0001 dihentikan/)).toBeInTheDocument();
      fireEvent.click(d.getByRole("button", { name: "Batalkan pengajuan" }));
      expect(await d.findByText("Alasan wajib diisi (minimal 3 karakter).")).toBeInTheDocument();
      expect(count(f, CANCEL)).toBe(0);
      expect(await seriousViolations(document.body)).toEqual([]);
      fireEvent.change(d.getByLabelText("Alasan"), { target: { value: " Approver keluar " } });
      fireEvent.click(d.getByRole("button", { name: "Batalkan pengajuan" }));
      expect(await screen.findByText("Pengajuan dibatalkan. Dokumen kembali menjadi draf.")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(f.calls.find((c) => c.key === CANCEL)?.body).toEqual({ reason: "Approver keluar" });
      await waitFor(() => expect(count(f, PENDING)).toBe(2));
    });

    it("pengaju membatalkan tanpa alasan", async () => {
      const f = start({ [DET]: () => jsonResponse(200, { ...manager, can_comment: true, cancel_as: "submitter" }) }, `/approvals?id=${RID}`);
      const d = await dialog();
      expect(d.getByLabelText("Alasan (opsional)")).toBeInTheDocument();
      fireEvent.click(d.getByRole("button", { name: "Batalkan pengajuan" }));
      await waitFor(() => expect(f.calls.find((c) => c.key === CANCEL)?.body).toEqual({ reason: null }));
    });

    it("sudah diputuskan orang lain: dialog tertutup dan data dimuat ulang; galat lain tetap di dialog", async () => {
      let status = 403;
      const f = start({ [CANCEL]: () => (status === 403 ? problem(403, "plan.read_only") : problem(409, "approval.not_pending")) });
      const d = await dialog();
      fireEvent.change(d.getByLabelText("Alasan"), { target: { value: "macet" } });
      fireEvent.click(d.getByRole("button", { name: "Batalkan pengajuan" }));
      expect(await d.findByRole("alert")).toHaveTextContent(/Langganan tidak aktif/);
      status = 409;
      fireEvent.click(d.getByRole("button", { name: "Batalkan pengajuan" }));
      expect(await screen.findByText(/Permintaan sudah berubah/)).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      await waitFor(() => expect(count(f, DET)).toBe(2));
    });
  });
});
