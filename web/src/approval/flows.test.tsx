import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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

  it("membuat alur mengirim body yang benar", async () => {
    const f = setup({ "POST /api/v1/approval/flows": () => jsonResponse(201, FLOW) });
    render(<App />);
    await screen.findByText("Alur Penjualan");
    type("Jenis dokumen", " sales.order ");
    type("Nama alur", "Alur Baru");
    fireEvent.click(screen.getByRole("button", { name: "Buat alur" }));
    expect(await screen.findByText("Alur dibuat.")).toBeInTheDocument();
    expect(body(f, "POST /api/v1/approval/flows")).toEqual({ document_type: "sales.order", name: "Alur Baru" });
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
});
