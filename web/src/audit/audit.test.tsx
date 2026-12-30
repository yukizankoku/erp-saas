import { startOfDay } from "@erp/i18n";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { CHOICES, jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import { changeRows } from "./api";

const EVENTS = "GET /api/v1/audit/events";
const E1 = {
  id: "0192a000-0000-7000-8000-000000000001",
  occurred_at: "2026-12-20T03:00:00Z",
  action: "update",
  entity_type: "companies",
  entity_id: "0192a000-0000-7000-8000-0000000000c1",
  company_id: null,
  actor_user_id: TOKEN.user.id,
  actor_name: "Ani <b>Tester</b>",
  source: "ui",
  ip: "203.0.113.7",
  user_agent: "Mozilla",
  changes: { legal_name: { old: "PT Lama", new: "<img src=x>" }, npwp: { old: "[redacted]", new: "[redacted]" }, note: { new: null } },
};
const E2 = {
  ...E1, id: "0192a000-0000-7000-8000-000000000002", action: "login", entity_type: "tabel_baru", actor_user_id: "22222222-2222-2222-2222-222222222222",
  actor_name: null, entity_id: null, ip: null, user_agent: null, changes: null,
};
const E3 = { ...E1, id: "0192a000-0000-7000-8000-000000000003", action: "purge", actor_user_id: null, actor_name: null, source: "system" };

const page = (items: unknown[], next_cursor: string | null = null) => jsonResponse(200, { items, next_cursor });

function setup(events: (r: Request) => Response | Promise<Response> = () => page([E1, E2, E3]), more: Record<string, () => Response> = {}) {
  const f = mockApi({ "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN), [EVENTS]: events, ...more });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/audit");
  return f;
}
const searches = (f: ReturnType<typeof setup>) => f.calls.filter((c) => c.key === EVENTS).map((c) => new URLSearchParams(c.search));

beforeEach(() => localStorage.clear());

describe("Log audit", () => {
  it("menampilkan peristiwa & rincian sebagai teks, nilai redaksi disamarkan, tanpa pelanggaran axe", async () => {
    setup();
    const { container } = render(<App />);
    expect(await screen.findByText("Ani <b>Tester</b>")).toBeInTheDocument();
    expect(screen.getByText("22222222")).toBeInTheDocument(); // bukan anggota → id pendek
    expect(screen.getByText("tabel_baru")).toBeInTheDocument(); // jenis tak dikenal → nama teknis
    const system = screen.getAllByRole("row").find((r) => within(r).queryByText("Hapus permanen"))!;
    expect(within(system).getAllByText("Sistem")).toHaveLength(2);

    fireEvent.click(screen.getByRole("button", { name: /^Lihat rincian: Ubah, / }));
    expect(screen.getByText("PT Lama")).toBeInTheDocument();
    expect(screen.getByText("<img src=x>")).toBeInTheDocument();
    expect(screen.getAllByText("(disamarkan)")).toHaveLength(2);
    expect(screen.getByText("203.0.113.7")).toBeInTheDocument();
    expect(container.querySelector("main img, main b")).toBeNull();
    expect(await seriousViolations(document.body)).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: /^Tutup rincian: Ubah, / }));
    expect(screen.queryByText("PT Lama")).toBeNull();
  });

  it("filter dikirim ke API; tanggal = batas hari pada zona user, akhir eksklusif", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("tabel_baru");
    fireEvent.change(screen.getByLabelText("Aksi"), { target: { value: "update" } });
    fireEvent.change(screen.getByLabelText("Jenis data"), { target: { value: "companies" } });
    fireEvent.change(screen.getByLabelText("Dari tanggal"), { target: { value: "2026-12-01" } });
    fireEvent.change(screen.getByLabelText("Sampai tanggal"), { target: { value: "2026-12-02" } });
    await waitFor(() => expect(searches(f).at(-1)!.get("date_to")).not.toBeNull());
    const q = searches(f).at(-1)!;
    expect(q.getAll("action")).toEqual(["update"]);
    expect(q.get("entity_type")).toBe("companies");
    expect(Date.parse(q.get("date_to")!) - Date.parse(q.get("date_from")!)).toBe(2 * 86_400_000);
    expect(q.get("cursor")).toBeNull();
  });

  it("tidak dibatasi perusahaan aktif: semua tampil dulu, lalu bisa disaring per perusahaan (#357)", async () => {
    const [A, B] = ["0192a000-0000-7000-8000-0000000000a1", "0192a000-0000-7000-8000-0000000000b1"];
    const headers: (string | null)[] = [];
    const f = setup((r) => { headers.push(r.headers.get("X-Company-Id")); return page([E1, { ...E2, company_id: B }]); }, {
      [CHOICES]: () => jsonResponse(200, { items: [{ id: A, code: "A", legal_name: "PT Alfa" }, { id: B, code: "B", legal_name: "PT Beta" }], total: 2, page: 1, page_size: 200, groups: null }),
    });
    render(<App />);
    await screen.findByText("tabel_baru");
    const main = within(screen.getByRole("main"));
    const pick = await main.findByLabelText("Perusahaan");
    expect(searches(f).at(-1)!.get("company_id")).toBeNull();
    fireEvent.click(await main.findByRole("button", { name: /^Lihat rincian: Masuk, / }));
    expect(main.getByText("PT Beta", { selector: "dd" })).toBeInTheDocument();
    fireEvent.change(pick, { target: { value: B } });
    await waitFor(() => expect(searches(f).at(-1)!.get("company_id")).toBe(B));
    expect(headers.every((h) => h === null)).toBe(true);
    fireEvent.click(main.getByRole("button", { name: "Hapus filter" }));
    await waitFor(() => expect(searches(f).at(-1)!.get("company_id")).toBeNull());
  });

  it("rentang terbalik atau tahun belum lengkap tidak dikirim", async () => {
    const f = setup();
    render(<App />);
    await screen.findByText("tabel_baru");
    const before = searches(f).length;
    fireEvent.change(screen.getByLabelText("Dari tanggal"), { target: { value: "0002-01-01" } });
    expect(await screen.findByText("Rentang tanggal tidak valid.")).toBeInTheDocument();
    expect(searches(f)).toHaveLength(before);
    fireEvent.click(screen.getByRole("button", { name: "Hapus filter" }));
    expect(await screen.findByText("tabel_baru")).toBeInTheDocument();
  });

  it("muat lagi memakai kursor dan menambah baris; galat halaman berikutnya bisa dicoba lagi", async () => {
    let fail = true;
    const f = setup((r) => {
      if (!new URL(r.url).searchParams.get("cursor")) return page([E1], "cur-1");
      if (fail) return problem(500, "internal");
      return page([E2]);
    });
    render(<App />);
    const more = await screen.findByRole("button", { name: "Muat lagi" });
    more.focus();
    fireEvent.click(more);
    expect(await screen.findByText("Log audit gagal dimuat.")).toBeInTheDocument();
    expect(screen.getByText("Ani <b>Tester</b>")).toBeInTheDocument(); // baris lama bertahan
    expect(more).toHaveFocus(); // tombol yang sama kini "Coba lagi", di bawah tabel
    expect(more).toHaveTextContent("Coba lagi");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByText("tabel_baru")).toBeInTheDocument();
    expect(screen.getByText("Ani <b>Tester</b>")).toBeInTheDocument();
    expect(searches(f).at(-1)!.get("cursor")).toBe("cur-1");
    expect(screen.queryByRole("button", { name: "Muat lagi" })).toBeNull();
  });

  it("respons basi dari filter lama diabaikan", async () => {
    let release: (r: Response) => void = () => {};
    setup((r) =>
      new URL(r.url).searchParams.get("action") ? page([E2]) : new Promise<Response>((res) => { release = res; }),
    );
    render(<App />);
    fireEvent.change(await screen.findByLabelText("Aksi"), { target: { value: "login" } });
    expect(await screen.findByText("tabel_baru")).toBeInTheDocument();
    release(page([E1]));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("Ani <b>Tester</b>")).toBeNull();
    expect(screen.getByText("tabel_baru")).toBeInTheDocument();
  });

  it("403 → pesan izin; kosong → pesan kosong", async () => {
    setup(() => problem(403, "iam.permission_denied"));
    const { unmount } = render(<App />);
    expect(await screen.findByText("Anda tidak berhak melihat log audit.")).toBeInTheDocument();
    unmount();
    setup(() => page([]));
    render(<App />);
    expect(await screen.findByText("Belum ada catatan audit.")).toBeInTheDocument();
  });
});

describe("changeRows", () => {
  it("membedakan perubahan, snapshot, dan nilai objek biasa", () => {
    expect(changeRows({ a: { old: 1, new: 2 }, b: "x", c: { new: 1, other: 2 }, d: false, e: "" })).toEqual([
      { field: "a", diff: true, old: { kind: "text", text: "1" }, new: { kind: "text", text: "2" } },
      { field: "b", diff: false, new: { kind: "text", text: "x" } },
      { field: "c", diff: false, new: { kind: "text", text: '{"new":1,"other":2}' } },
      { field: "d", diff: false, new: { kind: "text", text: "false" } },
      { field: "e", diff: false, new: { kind: "empty" } },
    ]);
    expect(changeRows(null)).toEqual([]);
    // `old` tak tercatat ≠ kosong; redaksi bertingkat ikut disamarkan.
    expect(changeRows({ x: { new: 1 }, cf: { new: { nik: "[redacted]" } } })).toEqual([
      { field: "x", diff: true, new: { kind: "text", text: "1" } },
      { field: "cf", diff: true, new: { kind: "text", text: '{"nik":"•••"}' } },
    ]);
  });
});

describe("startOfDay", () => {
  it.each([
    ["2026-12-01", "Asia/Jakarta", 0, "2026-11-30T17:00:00.000Z"],
    ["2026-12-31", "Asia/Jakarta", 1, "2026-12-31T17:00:00.000Z"],
    ["2026-03-08", "America/New_York", 0, "2026-03-08T05:00:00.000Z"], // hari mulai DST
    ["2026-03-08", "America/New_York", 1, "2026-03-09T04:00:00.000Z"],
    ["2026-11-01", "America/New_York", 1, "2026-11-02T05:00:00.000Z"], // hari akhir DST
    ["2026-09-06", "America/Santiago", 0, "2026-09-06T04:00:00.000Z"], // 00:00 dilompati DST
    ["2026-11-01", "America/Havana", 0, "2026-11-01T04:00:00.000Z"], // 00:00 terjadi dua kali
  ])("%s %s +%i", (d, tz, add, iso) => expect(startOfDay(d, tz, add).toISOString()).toBe(iso));
});
