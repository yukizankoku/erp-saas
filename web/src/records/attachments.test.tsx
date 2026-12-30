import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { warehouseMeta } from "../org/metaFixtures";

const C1 = "0192a000-0000-7000-8000-000000000001";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const COMPANY = { id: C1, version: 1, code: "C1", legal_name: "PT Alfa", functional_currency: "IDR", timezone: "Asia/Jakarta" };
const ROW = { id: R1, version: 3, company_id: C1, code: "WH1", name: "Gudang Utama", branch_id: null };
const LIST = "GET /api/v1/attachments";
const TICKET = "POST /api/v1/attachments/uploads";
const MENU = [{ key: "demo.item", label: "menu.org.warehouse", module: "demo", icon: "box", order: 1, route: "/demo/items", model: "demo.item", children: [] }];
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length });
const file = (id: string, filename: string, extra: object = {}) => ({
  uploaded_by_name: "Budi", added_after_approval: false, id, filename, parent_model: "demo.item", parent_id: R1, size_bytes: 2048, content_type: "application/pdf", sha256: "x", status: "ready", uploaded_by: "u1", created_at: "2026-12-29T03:00:00Z", ...extra,
});
const workflow = { field: "approval_status", states: ["draft", "approved"].map((value) => ({ value, labelKey: `approvals.status.${value}`, tone: "neutral" })), actions: [] };

function setup(panel: object | null, handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}, status?: string) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    "GET /api/v1/org/companies": () => page([COMPANY]),
    "GET /api/v1/meta/models/demo.item": () => jsonResponse(200, { ...warehouseMeta(true), key: "demo.item", endpoints: { base: "/demo/items" }, panels: panel ? [panel] : [], ...(status && { workflow }) }),
    "GET /api/v1/demo/items": () => page([ROW]),
    [`GET /api/v1/demo/items/${R1}`]: () => jsonResponse(200, { ...ROW, approval_status: status }),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", `/demo/items?id=${R1}`);
  return Object.assign(f, render(<App />));
}

/** Kepala berkas PNG saja: cukup untuk membaca ukurannya. */
function pngHead(width: number, height: number) {
  const head = new DataView(new ArrayBuffer(33));
  [0x89504e47, 0x0d0a1a0a, 13, 0x49484452, width, height].forEach((word, i) => head.setUint32(i * 4, word));
  return head.buffer;
}

const panel = async () => within(await screen.findByRole("complementary", { name: "Lampiran" }));

beforeEach(() => localStorage.clear());
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Panel lampiran", () => {
  it("mengunggah beberapa berkas; yang gagal disebut namanya dan daftar dimuat ulang", async () => {
    const stored: string[] = [];
    let tickets = 0;
    const f = setup({ key: "attachments", upload: true }, {
      [LIST]: () => jsonResponse(200, stored.map((name, i) => file(`f${i}`, name))),
      [TICKET]: () => {
        tickets += 1;
        if (tickets === 2) return problem(413, "attachment.too_large");
        return jsonResponse(201, { attachment: file(`f${tickets}`, "x"), upload: { url: `/store/${tickets}`, method: "PUT", headers: { "Content-Type": "application/octet-stream" }, expires_at: "" } });
      },
      "PUT /store/1": () => new Response(null, { status: 200 }),
      "PUT /store/3": () => new Response(null, { status: 403 }),
      "POST /api/v1/attachments/f1/confirm": () => {
        stored.push("a.pdf");
        return jsonResponse(200, file("f1", "a.pdf"));
      },
    });
    const side = await panel();
    expect(await side.findByText("Belum ada lampiran.")).toBeInTheDocument();
    expect(await seriousViolations(f.container)).toEqual([]);
    const files = ["a.pdf", "besar.pdf", "putus.pdf"].map((name) => new File(["isi"], name));
    fireEvent.change(side.getByLabelText("Tambah lampiran"), { target: { files } });
    expect(await side.findByText("Berkas terlampir: 1.")).toBeInTheDocument();
    expect(await side.findByRole("button", { name: "Unduh a.pdf" })).toBeInTheDocument();
    expect(side.queryByRole("button", { name: /^Hapus/ })).not.toBeInTheDocument(); // izin mengunggah saja tidak cukup
    const failures = within(side.getByRole("alert")).getAllByRole("listitem").map((li) => li.textContent);
    expect(failures).toEqual([
      "besar.pdf: Ukuran berkas melebihi batas per berkas.",
      "putus.pdf: Berkas gagal dikirim. Periksa koneksi, lalu coba lagi.",
    ]);
    expect(f.calls.find((c) => c.key === TICKET)?.body).toEqual({ parent_model: "demo.item", parent_id: R1, filename: "a.pdf", size_bytes: 3 });
    expect(f.calls.some((c) => c.key.includes("f3/confirm"))).toBe(false);
  });

  it("mengunduh lewat tautan berumur pendek dari server", async () => {
    const opened: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      opened.push(this.getAttribute("href") ?? "");
    });
    setup({ key: "attachments", upload: false }, {
      [LIST]: () => jsonResponse(200, [file("f1", "kontrak.pdf")]),
      "GET /api/v1/attachments/f1/download-url": () => jsonResponse(200, { url: "https://store.test/f1?sig=1", expires_at: "", filename: "kontrak.pdf" }),
    });
    const side = await panel();
    fireEvent.click(await side.findByRole("button", { name: "Unduh kontrak.pdf" }));
    await vi.waitFor(() => expect(opened).toEqual(["https://store.test/f1?sig=1"]));
    expect(side.queryByLabelText("Tambah lampiran")).not.toBeInTheDocument(); // tanpa izin unggah
    expect(side.queryByRole("button", { name: /^Hapus/ })).not.toBeInTheDocument();
  });

  it("gagal memuat bisa dicoba lagi; tanpa panel di metadata tidak ada permintaan", async () => {
    let reads = 0;
    setup({ key: "attachments", upload: true }, { [LIST]: () => (reads++ ? jsonResponse(200, [file("f1", "a.pdf")]) : problem(500, "internal")) });
    const side = await panel();
    expect(await side.findByText("Lampiran gagal dimuat.")).toBeInTheDocument();
    fireEvent.click(side.getByRole("button", { name: "Coba lagi" }));
    expect(await side.findByText("a.pdf")).toBeInTheDocument();
  });

  it("pratinjau memakai tipe hasil deteksi server; gambar di dialog, PDF di tab baru, selain itu tidak ada", async () => {
    const made: Blob[] = [];
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: (b: Blob) => `blob:${made.push(b)}`, revokeObjectURL: () => undefined }));
    const link = (id: string) => ({ [`GET /api/v1/attachments/${id}/download-url`]: () => jsonResponse(200, { url: `/store/${id}`, expires_at: "", filename: id }) });
    const f = setup({ key: "attachments", upload: false }, {
      [LIST]: () => jsonResponse(200, [
        file("f1", "foto.png", { content_type: "image/png" }), file("f2", "kontrak.pdf"), file("f3", "rusak.png", { content_type: "image/png" }),
        file("f4", "halaman.pdf", { content_type: "text/html" }), file("f5", "x", { content_type: "constructor" }), file("f6", "y", { content_type: null }),
        file("f7", "raksasa.png", { content_type: "image/png" }),
      ]),
      ...link("f1"), ...link("f2"), ...link("f3"), ...link("f7"),
      // Penyimpanan selalu menjawab tipe opak; isinya tidak menentukan tipe tampilan.
      "GET /store/f1": () => new Response(pngHead(321, 123), { headers: { "Content-Type": "text/html" } }),
      "GET /store/f2": () => new Response("isi"),
      "GET /store/f3": () => new Response(null, { status: 403 }),
      "GET /store/f7": () => new Response(pngHead(30_000, 30_000)),
    });
    const side = await panel();
    expect((await side.findAllByRole("button", { name: /^Pratinjau/ })).map((b) => b.getAttribute("aria-label"))).toEqual(["Pratinjau foto.png", "Pratinjau kontrak.pdf", "Pratinjau rusak.png", "Pratinjau raksasa.png"]);
    const open = async (name: string) => {
      fireEvent.click(side.getByRole("button", { name: `Pratinjau ${name}` }));
      return within(await screen.findByRole("dialog", { name }));
    };

    let dialog = await open("foto.png");
    const image = await dialog.findByRole("img", { name: "foto.png" });
    expect([image.getAttribute("src"), made[0]?.type]).toEqual(["blob:1", "image/png"]);
    expect(await seriousViolations(f.container)).toEqual([]);
    fireEvent.error(image); // isi berkasnya tidak bisa digambar
    expect(dialog.getByRole("alert")).toHaveTextContent("Pratinjau gagal dimuat.");
    fireEvent.click(dialog.getByRole("button", { name: "Tutup" }));

    dialog = await open("kontrak.pdf");
    const pdf = await dialog.findByRole("link", { name: "Buka PDF di tab baru" });
    expect([pdf.getAttribute("href"), pdf.getAttribute("target"), made[1]?.type]).toEqual(["blob:2", "_blank", "application/pdf"]);
    fireEvent.click(dialog.getByRole("button", { name: "Tutup" }));

    dialog = await open("rusak.png");
    expect(await dialog.findByRole("alert")).toHaveTextContent("Pratinjau gagal dimuat.");
    fireEvent.click(dialog.getByRole("button", { name: "Tutup" }));

    dialog = await open("raksasa.png"); // tidak pernah diberikan ke peramban, tetapi tetap bisa diunduh
    expect(await dialog.findByRole("alert")).toHaveTextContent("Gambar ini terlalu besar untuk ditampilkan di sini.");
    expect(dialog.queryByRole("img")).toBeNull();
    expect(dialog.getByRole("button", { name: "Unduh" })).toBeEnabled();
    expect(made).toHaveLength(2);
  });

  it("menghapus berkas setelah konfirmasi; yang ditolak server disebut alasannya", async () => {
    let files = [file("f1", "a.pdf"), file("f2", "b.pdf")];
    let refuse = true;
    const f = setup({ key: "attachments", upload: true, delete: true }, {
      [LIST]: () => jsonResponse(200, files),
      "DELETE /api/v1/attachments/f1": () => {
        if (refuse) return problem(409, "attachment.parent_approved");
        files = files.slice(1);
        return new Response(null, { status: 204 });
      },
    });
    const side = await panel();
    expect(await side.findAllByText(/Budi$/)).toHaveLength(2);
    const remove = () => f.calls.filter((c) => c.key.startsWith("DELETE")).length;
    fireEvent.click(side.getByRole("button", { name: "Hapus a.pdf" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Hapus a.pdf?" }));
    expect(dialog.queryByText(/tidak bisa menyetujui/)).not.toBeInTheDocument(); // model tanpa persetujuan
    expect(remove()).toBe(0);
    fireEvent.click(dialog.getByRole("button", { name: "Hapus berkas" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Berkas pada data yang sudah disetujui tidak bisa dihapus.");
    refuse = false;
    fireEvent.click(dialog.getByRole("button", { name: "Hapus berkas" }));
    await vi.waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await vi.waitFor(() => expect(side.queryByRole("button", { name: "Unduh a.pdf" })).not.toBeInTheDocument());
    expect(side.getByRole("button", { name: "Unduh b.pdf" })).toBeInTheDocument();
    expect(remove()).toBe(2);
  });

  it.each([["draft", true], ["approved", false]])("data berpersetujuan (%s): tanda berkas susulan dan peringatan penyetuju", async (status, deletable) => {
    setup({ key: "attachments", upload: true, delete: true }, { [LIST]: () => jsonResponse(200, [file("f1", "a.pdf"), file("f2", "b.pdf", { added_after_approval: true })]) }, status);
    const side = await panel();
    const rows = await side.findAllByRole("listitem");
    expect(rows.map((li) => within(li).queryByText("Ditambah setelah persetujuan terakhir") !== null)).toEqual([false, true]);
    expect(side.queryAllByRole("button", { name: /^Hapus/ })).toHaveLength(deletable ? 2 : 0);
    expect(side.queryByText(/berkas yang ada tidak bisa dihapus/) === null).toBe(deletable);
    expect(side.getByText(/Anda tidak bisa menyetujui data ini/)).toBeInTheDocument();
  });

  it("tidak tampil tanpa izin", async () => {
    const f = setup(null);
    await screen.findByDisplayValue("Gudang Utama");
    expect(screen.queryByRole("complementary", { name: "Lampiran" })).not.toBeInTheDocument();
    expect(f.calls.some((c) => c.key === LIST)).toBe(false);
  });
});
