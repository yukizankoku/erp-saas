import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";

const FID = "0192a000-0000-7000-8000-000000000001";
const VID = "0192a000-0000-7000-8000-000000000002";
const RID = "0192a000-0000-7000-8000-000000000003";
const FLOW = { id: FID, document_type: "sales.order", company_id: null, name: "Alur Penjualan", is_active: true, created_at: "2026-12-01T03:00:00Z" };
const LIST = { items: [FLOW], page: 1, page_size: 100, has_more: false };
const level = { id: "l1", level_no: 1, name: "Manajer", approver_type: "position", approver_membership_id: null, approver_role_id: null, approver_ref: "MGR" };
const route = { id: RID, name: "Default", priority: 0, condition: null, levels: [level] };
const draft = { id: VID, flow_id: FID, version_no: 2, status: "draft", published_at: null, routes: [route] };
const pub = { id: "v1", flow_id: FID, version_no: 1, status: "published", published_at: "2026-12-02T03:00:00Z", routes: [{ ...route, id: "r0", name: "<b>Terbit</b>" }] };
const DETAIL = { ...FLOW, versions: [pub, draft] };
const LISTK = "GET /api/v1/approval/flows";
const DETK = `GET /api/v1/approval/flows/${FID}`;

function setup(handlers: Record<string, (r: Request) => Response> = {}, url = "/settings/approval-flows") {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [LISTK]: () => jsonResponse(200, LIST),
    [DETK]: () => jsonResponse(200, DETAIL),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", url);
  return f;
}
const body = (f: ReturnType<typeof mockApi>, key: string) => f.calls.find((c) => c.key === key)?.body;
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => localStorage.clear());

describe("Alur approval", () => {
  it("menampilkan daftar tanpa pelanggaran axe", async () => {
    setup();
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Alur Persetujuan" })).toBeInTheDocument();
    expect(await screen.findByText("Alur Penjualan")).toBeInTheDocument();
    expect(screen.getByText("sales.order")).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("daftar dan detail menyebut nama jenis dokumen, bukan kodenya", async () => {
    const named = { ...FLOW, document_type: "org.branch" };
    setup({ [LISTK]: () => jsonResponse(200, { ...LIST, items: [named] }), [DETK]: () => jsonResponse(200, { ...DETAIL, ...named }) }, `/settings/approval-flows?id=${FID}`);
    render(<App />);
    expect(await screen.findByRole("cell", { name: "Cabang" })).toBeInTheDocument();
    expect(await screen.findByText(/\(Cabang\)/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("org.branch");
  });

  it("membuat alur mengirim body yang benar", async () => {
    const f = setup({
      "POST /api/v1/approval/flows": () => jsonResponse(201, FLOW),
      "GET /api/v1/approval/document-types": () => jsonResponse(200, { items: ["org.branch"] }),
    });
    render(<App />);
    await screen.findByText("Alur Penjualan");
    // Pilihan memakai nama data; yang dikirim tetap kodenya.
    expect(await screen.findByRole("option", { name: "Cabang" })).toBeInTheDocument();
    type("Jenis dokumen", "org.branch");
    type("Nama alur", "Alur Baru");
    fireEvent.click(screen.getByRole("button", { name: "Buat alur" }));
    expect(await screen.findByText("Alur dibuat.")).toBeInTheDocument();
    expect(body(f, "POST /api/v1/approval/flows")).toEqual({ document_type: "org.branch", name: "Alur Baru" });
  });

  it("422 ditampilkan per field (loc dan kode approval.*), tanpa teks server", async () => {
    let n = 0;
    setup({
      "POST /api/v1/approval/flows": () =>
        n++ === 0
          ? jsonResponse(422, { code: "validation_error", title: "x", errors: [{ loc: ["body", "name"], msg: "<script>bad</script>", type: "x" }] }, "application/problem+json")
          : problem(422, "approval.document_type_unknown"),
    });
    render(<App />);
    await screen.findByText("Alur Penjualan");
    type("Jenis dokumen", "x.y");
    type("Nama alur", "N");
    fireEvent.click(screen.getByRole("button", { name: "Buat alur" }));
    expect(await screen.findByText("Nilai tidak valid.")).toBeInTheDocument();
    expect(screen.getByLabelText("Nama alur")).toHaveAttribute("aria-invalid", "true");
    expect(screen.queryByText(/bad/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Buat alur" }));
    expect(await screen.findByText(/belum terdaftar untuk approval/)).toBeInTheDocument();
    expect(screen.getByLabelText("Jenis dokumen")).toHaveAttribute("aria-invalid", "true");
  });

  it("jenis yang sudah punya alur ditolak dengan pesan di isian jenis dokumen", async () => {
    setup({
      "POST /api/v1/approval/flows": () => problem(409, "approval.flow_exists"),
      "GET /api/v1/approval/document-types": () => jsonResponse(200, { items: ["org.branch"] }),
    });
    render(<App />);
    await screen.findByRole("option", { name: "Cabang" });
    type("Jenis dokumen", "org.branch");
    type("Nama alur", "Alur kedua");
    fireEvent.click(screen.getByRole("button", { name: "Buat alur" }));
    expect(await screen.findByText(/sudah punya alur/)).toBeInTheDocument();
    expect(screen.getByLabelText("Jenis dokumen")).toHaveAttribute("aria-invalid", "true");
  });

  it("detail: versi terbit read-only, teks tak tepercaya sebagai teks, tambah level kirim body benar", async () => {
    const f = setup({ [`POST /api/v1/approval/routes/${RID}/levels`]: () => jsonResponse(201, level) }, `/settings/approval-flows?id=${FID}`);
    render(<App />);
    expect(await screen.findByText("Versi 2")).toBeInTheDocument();
    expect(screen.getByText("<b>Terbit</b>")).toBeInTheDocument();
    expect(screen.getByText(/tidak mengubah approval yang sedang berjalan/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Terbitkan versi/ })).toHaveLength(1);
    expect(screen.getAllByLabelText("Nama jenjang")).toHaveLength(1);
    type("Urutan jenjang (1-50)", "2");
    type("Nama jenjang", "Direktur");
    fireEvent.change(screen.getByLabelText("Tipe approver", { selector: "select" }), { target: { value: "position" } });
    type("Kode jabatan", "DIR");
    fireEvent.click(screen.getByRole("button", { name: "Tambah jenjang" }));
    expect(await screen.findByText("Jenjang ditambahkan.")).toBeInTheDocument();
    expect(body(f, `POST /api/v1/approval/routes/${RID}/levels`)).toEqual({ level_no: 2, name: "Direktur", approver_type: "position", ref: "DIR" });
  });

  it("terbitkan memanggil endpoint hanya setelah konfirmasi", async () => {
    const f = setup({ [`POST /api/v1/approval/versions/${VID}/publish`]: () => jsonResponse(200, { ...draft, status: "published" }) }, `/settings/approval-flows?id=${FID}`);
    render(<App />);
    await screen.findByText("Versi 2");
    fireEvent.click(screen.getByRole("button", { name: "Terbitkan versi 2" }));
    expect(f.calls.some((c) => c.key.endsWith("/publish"))).toBe(false);
    fireEvent.click(await screen.findByRole("button", { name: "Terbitkan" }));
    expect(await screen.findByText("Versi diterbitkan.")).toBeInTheDocument();
    await waitFor(() => expect(f.calls.filter((c) => c.key.endsWith("/publish"))).toHaveLength(1));
  });

  it("403 pada penulisan menyembunyikan aksi ubah", async () => {
    setup({ "POST /api/v1/approval/flows": () => problem(403, "forbidden") }, `/settings/approval-flows?id=${FID}`);
    render(<App />);
    await screen.findByText("Versi 2");
    type("Jenis dokumen", "a.b");
    type("Nama alur", "N");
    fireEvent.click(screen.getByRole("button", { name: "Buat alur" }));
    expect((await screen.findAllByText("Anda tidak memiliki izin untuk mengubah alur persetujuan.")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Buat alur" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Terbitkan versi/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Tambah jenjang" })).toBeNull();
    expect(screen.getByText("Versi 2")).toBeInTheDocument();
  });

  const URL_DETAIL = `/settings/approval-flows?id=${FID}`;
  const ROUTEK = `POST /api/v1/approval/versions/${VID}/routes`;
  const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  const open = async (handlers: Record<string, (r: Request) => Response> = {}) => {
    const f = setup({ [ROUTEK]: () => jsonResponse(201, route), ...handlers }, URL_DETAIL);
    render(<App />);
    await screen.findByText("Versi 2");
    type("Nama route", "Besar");
    return f;
  };

  it("kondisi ditampilkan sebagai kalimat; yang tak terwakili tetap JSON", async () => {
    const nested = { not: { field: "amount", op: "is_empty" } };
    const v = { ...draft, routes: [{ ...route, condition: { field: "amount", op: "gt", value: "50000000" } }, { ...route, id: "r2", condition: nested }] };
    setup({ [DETK]: () => jsonResponse(200, { ...FLOW, versions: [v] }) }, URL_DETAIL);
    render(<App />);
    expect(await screen.findByText(/Nominal lebih dari 50\.000\.000/)).toBeInTheDocument();
    expect(screen.getByText(JSON.stringify(nested)).tagName).toBe("CODE");
  });

  it("syarat pada field yang tertutup bagi pembaca tidak tampil sebagai route default", async () => {
    const v = { ...draft, routes: [{ ...route, condition_hidden: true }, { ...route, id: "r2", name: "Umum" }] };
    setup({ [DETK]: () => jsonResponse(200, { ...FLOW, versions: [v] }) }, URL_DETAIL);
    render(<App />);
    expect(await screen.findByText(/ada, tetapi memakai field yang tidak boleh Anda lihat/)).toBeInTheDocument();
    expect(screen.getAllByText(/default \(tanpa kondisi\)/)).toHaveLength(1);
  });

  it("editor: tambah/hapus syarat memindah fokus, lolos axe, dan mengirim kondisi terstruktur", async () => {
    const f = await open();
    click("Tambah syarat");
    expect(screen.getByLabelText("Field")).toHaveFocus();
    type("Nilai", "50000000");
    click("Tambah syarat");
    const fields = screen.getAllByLabelText("Field");
    expect(fields[1]).toHaveFocus();
    fireEvent.change(fields[1]!, { target: { value: "custom" } });
    type("Kode kolom khusus", "cost_center");
    fireEvent.change(screen.getAllByLabelText("Operator")[1]!, { target: { value: "in" } });
    type("Nilai 1", "OPS");
    click("Tambah nilai syarat 2");
    expect(screen.getByLabelText("Nilai 2")).toHaveFocus();
    type("Nilai 2", "HR, GA");
    type("Gabungan syarat", "any");
    expect(await seriousViolations(document.body)).toEqual([]);
    click("Tambah route");
    expect(await screen.findByText("Route ditambahkan.")).toBeInTheDocument();
    expect(body(f, ROUTEK)).toEqual({
      name: "Besar",
      priority: 0,
      condition: { any: [{ field: "amount", op: "gt", value: "50000000" }, { field: "custom.cost_center", op: "in", value: ["OPS", "HR, GA"] }] },
    });
  });

  it("editor: hapus syarat terakhir mengembalikan route default; nilai salah diblokir", async () => {
    const f = await open();
    click("Tambah syarat");
    type("Nilai", "50.000.000");
    click("Tambah route");
    expect(await screen.findByText(/tanpa pemisah ribuan\.$/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Nilai")).toHaveFocus());
    expect(f.calls.some((c) => c.key === ROUTEK)).toBe(false);
    click("Hapus syarat 1");
    expect(screen.getByRole("button", { name: "Tambah syarat" })).toHaveFocus();
    click("Tambah route");
    await screen.findByText("Route ditambahkan.");
    expect(body(f, ROUTEK)).toEqual({ name: "Besar", priority: 0, condition: null });
  });

  it("#190: antara terbalik diblokir; JSON dengan nominal 1.500 diberi peringatan", async () => {
    const f = await open();
    click("Tambah syarat");
    fireEvent.change(screen.getByLabelText("Operator"), { target: { value: "between" } });
    type("Dari", "100");
    type("Sampai", "1");
    click("Tambah route");
    expect(await screen.findByText(/tidak akan pernah terpenuhi/)).toBeInTheDocument();
    expect(f.calls.some((c) => c.key === ROUTEK)).toBe(false);
    click("JSON");
    const label = "Kondisi (JSON, kosongkan untuk route default)";
    type(label, '{"field": "amount", "op": "gt", "value": "1.500"}');
    expect(screen.getByRole("note")).toHaveTextContent("dibaca sebagai 1,5");
    type(label, '{"field": "amount", "op": "gt", "value": "1500"}');
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  const C1 = "0192a000-0000-7000-8000-0000000000c1";
  const B1 = "0192a000-0000-7000-8000-0000000000b1";
  const ORG = {
    "GET /api/v1/org/companies": () => jsonResponse(200, { items: [{ id: C1, code: "PT1", legal_name: "PT Satu" }], page: 1, page_size: 200, has_more: false }),
    "GET /api/v1/org/branches": () => jsonResponse(200, { items: [{ id: B1, code: "JKT", name: "Cabang Jakarta", company_id: C1 }], page: 1, page_size: 200, has_more: false }),
  };

  it("#190: daftar route menampilkan nama company/cabang dan nominal campuran sebagai kalimat", async () => {
    const conds = [
      { all: [{ field: "company_id", op: "eq", value: C1 }, { field: "branch_id", op: "in", value: [B1] }] },
      { field: "amount", op: "in", value: [100, "200.5"] },
    ];
    const v = { ...draft, routes: conds.map((condition, i) => ({ ...route, id: `r${i}`, condition })) };
    setup({ ...ORG, [DETK]: () => jsonResponse(200, { ...FLOW, versions: [v] }) }, URL_DETAIL);
    render(<App />);
    expect(await screen.findByText(/Perusahaan sama dengan PT Satu dan Cabang salah satu dari Cabang Jakarta/)).toBeInTheDocument();
    expect(screen.getByText(/Nominal salah satu dari 100, 200,5/)).toBeInTheDocument();
    expect(screen.queryByText(/"200\.5"/)).not.toBeInTheDocument();
  });

  it("#190: company dan cabang dipilih dari daftar bernama", async () => {
    const f = await open(ORG);
    click("Tambah syarat");
    fireEvent.change(screen.getByLabelText("Field"), { target: { value: "company_id" } });
    await screen.findByRole("option", { name: "PT1 — PT Satu" });
    type("Nilai", C1);
    click("Tambah syarat");
    fireEvent.change(screen.getAllByLabelText("Field")[1]!, { target: { value: "branch_id" } });
    await screen.findByRole("option", { name: "JKT — Cabang Jakarta" });
    fireEvent.change(screen.getAllByLabelText("Nilai")[1]!, { target: { value: B1 } });
    expect(screen.getByText(/Pratinjau.*PT Satu.*Cabang Jakarta/)).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
    click("Tambah route");
    await screen.findByText("Route ditambahkan.");
    expect(body(f, ROUTEK)).toEqual({
      name: "Besar",
      priority: 0,
      condition: { all: [{ field: "company_id", op: "eq", value: C1 }, { field: "branch_id", op: "eq", value: B1 }] },
    });
  });

  it("JSON tak terwakili: pindah ke editor ditolak, isi utuh terkirim, galat server tampil", async () => {
    const text = '{"not": {"field": "amount", "op": "is_empty"}}';
    const f = await open({ [ROUTEK]: () => problem(422, "approval.condition_invalid") });
    click("JSON");
    type("Kondisi (JSON, kosongkan untuk route default)", text);
    click("Editor");
    expect(screen.getByRole("alert")).toHaveTextContent("tidak dapat ditampilkan di editor");
    expect(screen.getByLabelText("Kondisi (JSON, kosongkan untuk route default)")).toHaveValue(text);
    click("Tambah route");
    await waitFor(() => expect(screen.getByLabelText("Kondisi (JSON, kosongkan untuk route default)")).toHaveAttribute("aria-invalid", "true"));
    expect(body(f, ROUTEK)).toEqual({ name: "Besar", priority: 0, condition: JSON.parse(text) });
  });

  describe("ubah dan hapus isi draf", () => {
    const LVL = "0192a000-0000-7000-8000-000000000004";
    const row = { ...level, id: LVL, version: 3 };
    const big = { ...route, id: "0192a000-0000-7000-8000-000000000005", version: 2, name: "Besar", priority: 5, condition: { not: { field: "amount", op: "is_empty" } }, levels: [] };
    const versions = [pub, { ...draft, routes: [{ ...route, version: 4, levels: [row] }, big] }];
    const start = async (handlers: Record<string, (r: Request) => Response> = {}) => {
      const f = setup({ [DETK]: () => jsonResponse(200, { ...FLOW, versions }), ...handlers }, URL_DETAIL);
      render(<App />);
      await screen.findByText("Versi 2");
      return f;
    };
    const call = (f: ReturnType<typeof mockApi>, key: string) => f.calls.filter((c) => c.key === key);
    const noContent = () => new Response(null, { status: 204 });
    const dialog = async (button: string) => {
      click(button);
      return within(await screen.findByRole("dialog"));
    };
    const LEVELK = `/api/v1/approval/levels/${LVL}`;

    it("versi terbit tidak punya tombol ubah atau hapus", async () => {
      await start();
      expect(screen.getAllByRole("button", { name: /^(Ubah|Hapus) (route|jenjang) / })).toHaveLength(6);
      expect(screen.queryByRole("button", { name: "Ubah route <b>Terbit</b>" })).toBeNull();
      expect(await seriousViolations(document.body)).toEqual([]);
    });

    it("jenjang: mengirim If-Match, dan approver hanya bila berubah", async () => {
      const f = await start({ [`PATCH ${LEVELK}`]: () => jsonResponse(200, row) });
      let d = await dialog("Ubah jenjang Manajer");
      expect(d.getByLabelText("Kode jabatan")).toHaveValue("MGR");
      expect(await seriousViolations(document.body)).toEqual([]);
      fireEvent.change(d.getByLabelText("Nama jenjang"), { target: { value: "Kepala" } });
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      expect(await screen.findByText("Jenjang diubah.")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      d = await dialog("Ubah jenjang Manajer");
      fireEvent.change(d.getByLabelText("Tipe approver"), { target: { value: "role" } });
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      expect(await d.findByText("Wajib diisi.")).toBeInTheDocument();
      fireEvent.change(d.getByLabelText("ID peran"), { target: { value: RID } });
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      await waitFor(() => expect(call(f, `PATCH ${LEVELK}`)).toHaveLength(2));
      const [first, second] = call(f, `PATCH ${LEVELK}`);
      expect(first!.body).toEqual({ level_no: 1, name: "Kepala" });
      expect(first!.ifMatch).toBe('"3"');
      expect(second!.body).toEqual({ level_no: 1, name: "Manajer", approver_type: "role", role_id: RID });
    });

    it("route: kondisi yang tidak disentuh tidak dikirim, yang tak terwakili dibuka sebagai JSON", async () => {
      const key = `PATCH /api/v1/approval/routes/${big.id}`;
      const f = await start({ [key]: () => jsonResponse(200, big) });
      let d = await dialog("Ubah route Besar");
      expect((d.getByRole("textbox", { name: /JSON/ }) as HTMLTextAreaElement).value).toContain("is_empty");
      fireEvent.change(d.getByLabelText("Nama route"), { target: { value: "Sedang" } });
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      expect(await screen.findByText("Route diubah.")).toBeInTheDocument();
      d = await dialog("Ubah route Besar");
      fireEvent.change(d.getByRole("textbox", { name: /JSON/ }), { target: { value: "" } });
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      await waitFor(() => expect(call(f, key)).toHaveLength(2));
      expect(call(f, key).map((c) => c.body)).toEqual([
        { name: "Sedang", priority: 5 },
        { name: "Besar", priority: 5, condition: null },
      ]);
    });

    it("hapus hanya setelah konfirmasi", async () => {
      const key = `DELETE /api/v1/approval/routes/${big.id}`;
      const f = await start({ [key]: noContent, [`DELETE ${LEVELK}`]: noContent });
      let d = await dialog("Hapus route Besar");
      expect(d.getByText(/beserta seluruh jenjangnya/)).toBeInTheDocument();
      fireEvent.click(d.getByRole("button", { name: "Batal" }));
      expect(call(f, key)).toHaveLength(0);
      d = await dialog("Hapus route Besar");
      fireEvent.click(d.getByRole("button", { name: "Hapus route" }));
      expect(await screen.findByText("Route dihapus.")).toBeInTheDocument();
      expect(call(f, key)[0]!.ifMatch).toBe('"2"');
      d = await dialog("Hapus jenjang Manajer");
      fireEvent.click(d.getByRole("button", { name: "Hapus jenjang" }));
      expect(await screen.findByText("Jenjang dihapus.")).toBeInTheDocument();
    });

    it("409: pesan tampil di dialog dan detail dimuat ulang", async () => {
      const f = await start({ [`PATCH ${LEVELK}`]: () => problem(409, "record.version_conflict") });
      const before = call(f, DETK).length;
      const d = await dialog("Ubah jenjang Manajer");
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      expect(await d.findByRole("alert")).toHaveTextContent(/diubah oleh pengguna lain/);
      await waitFor(() => expect(call(f, DETK).length).toBe(before + 1));
    });

    it("403 menutup dialog dan menyembunyikan aksi", async () => {
      await start({ [`DELETE ${LEVELK}`]: () => problem(403, "permission.denied") });
      const d = await dialog("Hapus jenjang Manajer");
      fireEvent.click(d.getByRole("button", { name: "Hapus jenjang" }));
      expect(await screen.findByText("Anda tidak memiliki izin untuk mengubah alur persetujuan.")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.queryByRole("button", { name: /^Ubah / })).toBeNull();
    });
  });

  describe("approver berdasarkan nama (#281)", () => {
    const ROLE = "0192a000-0000-7000-8000-0000000000a1";
    const BUDI = "0192a000-0000-7000-8000-0000000000b1";
    const SARI = "0192a000-0000-7000-8000-0000000000b2";
    const GONE = "0192bbbb-0000-7000-8000-0000000000b3";
    const member = (id: string, full_name: string, status = "active") => ({ id, user_id: id, full_name, email: `${full_name.toLowerCase()}@example.com`, status, scope_all: true, roles: [], version: 1 });
    const page = (items: unknown[], has_more = false) => jsonResponse(200, { items, page: 1, page_size: 200, has_more });
    const lvl = (n: number, over: object) => ({ ...level, id: `lv${n}`, level_no: n, name: `L${n}`, version: 1, approver_type: "user", approver_ref: null, ...over });
    const levels = [
      lvl(1, { approver_type: "role", approver_role_id: ROLE }),
      lvl(2, { approver_membership_id: BUDI }),
      lvl(3, { approver_membership_id: SARI }),
      lvl(4, { approver_membership_id: GONE }),
    ];
    const ROLES = "GET /api/v1/iam/roles";
    const MEMBERS = "GET /api/v1/iam/members";
    const ADD = `POST /api/v1/approval/routes/${RID}/levels`;
    const start = async (handlers: Record<string, (r: Request) => Response> = {}) => {
      const f = setup(
        {
          [DETK]: () => jsonResponse(200, { ...FLOW, versions: [{ ...draft, routes: [{ ...route, version: 1, levels }] }] }),
          [ROLES]: () => page([{ id: ROLE, name: "Manajer Toko" }]),
          [MEMBERS]: (r) => page([member(BUDI, "Budi"), ...(new URL(r.url).searchParams.get("status") ? [] : [member(SARI, "Sari", "inactive")])]),
          [ADD]: () => jsonResponse(201, level),
          ...handlers,
        },
        `/settings/approval-flows?id=${FID}`,
      );
      render(<App />);
      await screen.findByText("Versi 2");
      return f;
    };
    const cells = () => screen.getAllByRole("button", { name: /^Ubah jenjang L/ }).map((b) => b.closest("tr")!.cells[3]!.textContent);
    const pickType = (value: string) => fireEvent.change(screen.getByLabelText("Tipe approver", { selector: "select" }), { target: { value } });

    it("tabel menampilkan nama, status nonaktif, dan yang di luar jangkauan", async () => {
      await start();
      await waitFor(() => expect(cells()).toEqual(["Manajer Toko", "Budi", "Sari (nonaktif)", "Tidak tersedia (0192bbbb)"]));
    });

    it("daftar anggota belum lengkap: ID tanpa klaim 'tidak tersedia'", async () => {
      await start({ [MEMBERS]: () => page([member(BUDI, "Budi")], true) });
      await waitFor(() => expect(cells()).toEqual(["Manajer Toko", "Budi", "0192a000", "0192bbbb"]));
    });

    it("memilih peran dari daftar dan anggota lewat pencarian", async () => {
      const scroll = vi.fn();
      Element.prototype.scrollIntoView = scroll; // tidak ada di jsdom
      const f = await start();
      type("Nama jenjang", "Kepala");
      fireEvent.change(await screen.findByLabelText("Peran", { selector: "select" }), { target: { value: ROLE } });
      fireEvent.click(screen.getByRole("button", { name: "Tambah jenjang" }));
      await waitFor(() => expect(f.calls.filter((c) => c.key === ADD)).toHaveLength(1));
      await screen.findByText("Jenjang ditambahkan.");
      type("Nama jenjang", "Direktur");
      pickType("user");
      const box = screen.getByRole("combobox", { name: "Anggota" });
      fireEvent.change(box, { target: { value: "bud" } });
      const option = await screen.findByRole("option", { name: "Budi (budi@example.com)" });
      // Digulir di dalam efek, yang bisa berjalan sesaat setelah pilihannya muncul di DOM.
      await waitFor(() => expect(scroll.mock.contexts).toContain(screen.getByRole("listbox")));
      fireEvent.keyDown(box, { key: "ArrowDown" });
      expect(scroll.mock.contexts).toContain(option);
      fireEvent.click(option);
      expect(box).toHaveValue("Budi (budi@example.com)");
      expect(await seriousViolations(document.body)).toEqual([]);
      fireEvent.click(screen.getByRole("button", { name: "Tambah jenjang" }));
      await waitFor(() => expect(f.calls.filter((c) => c.key === ADD)).toHaveLength(2));
      expect(f.calls.filter((c) => c.key === ADD).map((c) => c.body)).toEqual([
        { level_no: 1, name: "Kepala", approver_type: "role", role_id: ROLE },
        { level_no: 2, name: "Direktur", approver_type: "user", membership_id: BUDI },
      ]);
      expect(f.calls.some((c) => c.key === MEMBERS && c.search.includes("q=bud") && c.search.includes("status=active"))).toBe(true);
    });

    it("mengubah jenjang menampilkan nama approver sekarang dan tidak mengirimnya bila tetap", async () => {
      const key = "PATCH /api/v1/approval/levels/lv2";
      const f = await start({ [key]: () => jsonResponse(200, levels[1]) });
      await screen.findByText("Manajer Toko", { selector: "td" });
      fireEvent.click(screen.getByRole("button", { name: "Ubah jenjang L2" }));
      const d = within(await screen.findByRole("dialog"));
      expect(d.getByRole("combobox", { name: "Anggota" })).toHaveValue("Budi");
      fireEvent.click(d.getByRole("button", { name: "Simpan" }));
      await waitFor(() => expect(f.calls.find((c) => c.key === key)?.body).toEqual({ level_no: 2, name: "L2" }));
    });

    it("tanpa izin melihat peran atau anggota: kembali ke isian ID", async () => {
      await start({ [ROLES]: () => problem(403, "permission.denied"), [MEMBERS]: () => problem(403, "permission.denied") });
      expect(cells()).toEqual(["0192a000", "0192a000", "0192a000", "0192bbbb"]);
      expect(screen.getByLabelText("ID peran")).toBeInTheDocument();
      pickType("user");
      expect(screen.getByLabelText("ID keanggotaan pengguna")).toBeInTheDocument();
    });

    it("atasan langsung mengirim nilai yang diwajibkan server dan memberi tahu batasannya", async () => {
      const f = await start();
      type("Nama jenjang", "Atasan");
      pickType("supervisor");
      expect(screen.getByText(/belum bisa diterbitkan/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Tambah jenjang" }));
      await waitFor(() => expect(body(f, ADD)).toEqual({ level_no: 1, name: "Atasan", approver_type: "supervisor", ref: "1" }));
    });
  });
});
