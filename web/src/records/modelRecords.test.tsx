import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { warehouseMeta } from "../org/metaFixtures";

const C1 = "0192a000-0000-7000-8000-000000000001";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const B1 = "0192a000-0000-7000-8000-0000000000b1";
const COMPANY = { id: C1, version: 1, code: "C1", legal_name: "PT Alfa", functional_currency: "IDR", timezone: "Asia/Jakarta" };
const ROW = { id: R1, version: 3, company_id: C1, code: "WH1", name: "Gudang Utama", branch_id: B1, branch_id_label: "Jakarta" };
const API = "/api/v1/demo/items";
const META = "GET /api/v1/meta/models/demo.item";
const PAGE = "/demo/items";
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length });
/** Model hasil generate: bentuknya sama dengan gudang (company, cabang, kode, nama). */
const demoMeta = (actions = true) => ({ ...warehouseMeta(actions), key: "demo.item", endpoints: { base: "/demo/items" } });
const MENU = [{ key: "demo.item", label: "menu.org.warehouse", module: "demo", icon: "box", order: 1, route: PAGE, model: "demo.item", children: [] }];

function setup(path = PAGE, handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}, companies: unknown[] = [COMPANY]) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    "GET /api/v1/org/companies": () => page(companies),
    [META]: () => jsonResponse(200, demoMeta()),
    [`GET ${API}`]: () => page([ROW]),
    [`GET ${API}/${R1}`]: () => jsonResponse(200, ROW),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  const view = render(<App />);
  return Object.assign(f, view);
}

const save = () => fireEvent.click(screen.getByRole("button", { name: "Simpan" }));

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Halaman generik dari metadata", () => {
  it("menampilkan daftar; label rujukan dari baris, tanpa kolom perusahaan", async () => {
    const f = setup();
    expect(await screen.findByText("Gudang Utama")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Gudang" })).toBeInTheDocument();
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).not.toContain("Perusahaan");
    expect(await seriousViolations(f.container)).toEqual([]);
  });

  it("menambah record: alamat ?id=new, company aktif ikut terkirim, kembali ke daftar yang dimuat ulang", async () => {
    const f = setup(PAGE, { [`POST ${API}`]: () => jsonResponse(201, ROW) });
    await screen.findByText("Gudang Utama");
    const lists = () => f.calls.filter((c) => c.key === `GET ${API}`).length;
    const before = lists();
    fireEvent.click(screen.getByRole("button", { name: "Baru" }));
    expect(window.location.search).toBe("?id=new");
    const heading = await screen.findByRole("heading", { level: 2, name: "Tambah Gudang" });
    expect(heading).toHaveFocus();
    const form = within(screen.getByRole("region", { name: "Tambah Gudang" }));
    save();
    expect(await form.findAllByText("Wajib diisi.")).toHaveLength(2);
    fireEvent.change(form.getByLabelText(/^Kode/), { target: { value: "WH9" } });
    fireEvent.change(form.getByLabelText(/^Nama/), { target: { value: "Baru" } });
    expect(await seriousViolations(f.container)).toEqual([]);
    save();
    expect(await screen.findByText("Gudang disimpan.")).toBeVisible();
    expect(window.location.search).toBe("");
    expect(f.calls.find((c) => c.key === `POST ${API}`)?.body).toEqual({ company_id: C1, code: "WH9", name: "Baru" });
    await waitFor(() => expect(lists()).toBeGreaterThan(before));
  });

  it("membuka dari tautan, lalu menyimpan hanya perubahan dengan versi terakhir", async () => {
    const f = setup(`${PAGE}?id=${R1}`, { [`PATCH ${API}/${R1}`]: () => jsonResponse(200, { ...ROW, version: 4 }) });
    const name = await screen.findByDisplayValue("Gudang Utama");
    fireEvent.change(name, { target: { value: "Gudang Timur" } });
    save();
    expect(await screen.findByText("Gudang disimpan.")).toBeVisible();
    const patch = f.calls.find((c) => c.key === `PATCH ${API}/${R1}`);
    expect(patch).toMatchObject({ body: { name: "Gudang Timur" }, ifMatch: '"3"' });
  });

  it("desimal tampil tanpa nol presisi dan tidak dianggap berubah; riwayat memakai label, bukan nilai mentah", async () => {
    const meta = demoMeta();
    const extra = (key: string, type: string, more = {}) => ({ ...(meta.fields[2] as object), key, labelKey: key, type, required: false, ...more });
    const row = { ...ROW, limit: "1500000.5000", rate: "10.0000000000", kind: "a", active: true };
    const f = setup(`${PAGE}?id=${R1}`, {
      [META]: () => jsonResponse(200, {
        ...meta,
        fields: [...meta.fields, extra("limit", "money"), extra("rate", "number"), extra("active", "boolean"), extra("kind", "select", { options: [{ value: "a", labelKey: "org.edit" }] })],
        endpoints: { ...meta.endpoints, audit_entity_type: "demo_items" }, panels: [{ key: "audit" }],
      }),
      [`GET ${API}/${R1}`]: () => jsonResponse(200, row),
      [`GET /api/v1/audit/records/demo_items/${R1}`]: () => jsonResponse(200, {
        items: [{ id: "e1", occurred_at: "2026-12-01T03:00:00Z", action: "create", entity_type: "demo_items", entity_id: R1, company_id: C1, actor_user_id: null, actor_name: "Ani", source: "ui",
          changes: { company_id: C1, kind: "a", active: true, limit: "1500000.5", branch_id: B1 } }],
        next_cursor: null,
      }),
    });
    expect(await screen.findByLabelText("limit", { selector: "form input" })).toHaveValue("1500000,5");
    expect(screen.getByLabelText("rate", { selector: "form input" })).toHaveValue("10");
    const panel = await screen.findByRole("complementary", { name: "Riwayat" });
    await within(panel).findByText(/Ani/);
    const lines = within(panel).getAllByRole("listitem").map((li) => li.textContent);
    expect(lines.slice(1)).toEqual(["kind: Ubah", "active: Ya", "limit: 1.500.000,5", "Cabang: Jakarta"]);
    save();
    expect(await screen.findByText("Tidak ada perubahan untuk disimpan.")).toBeInTheDocument();
    expect(f.calls.some((c) => c.key.startsWith("PATCH"))).toBe(false);
  });

  it("nomor otomatis: kode boleh kosong saat membuat, wajib saat mengubah", async () => {
    const meta = demoMeta();
    const numbered = { ...meta, fields: meta.fields.map((x) => ((x as { key: string }).key === "code" ? { ...(x as object), required: false, autoNumber: true } : x)) };
    const f = setup(`${PAGE}?id=new`, { [META]: () => jsonResponse(200, numbered), [`POST ${API}`]: () => jsonResponse(201, ROW) });
    const form = within(await screen.findByRole("region", { name: "Tambah Gudang" }));
    fireEvent.change(await form.findByLabelText(/^Nama/), { target: { value: "Gudang Baru" } });
    expect(form.getByLabelText(/^Kode/)).toHaveAccessibleDescription("Kosongkan untuk nomor otomatis.");
    save();
    await waitFor(() => expect(f.calls.find((c) => c.key === `POST ${API}`)?.body).toEqual({ company_id: C1, name: "Gudang Baru" }));

    fireEvent.click(await screen.findByRole("button", { name: ROW.code }));
    fireEvent.change(await screen.findByDisplayValue(ROW.code), { target: { value: "" } });
    expect(screen.queryByText("Kosongkan untuk nomor otomatis.")).not.toBeInTheDocument();
    save();
    expect(await screen.findByText("Wajib diisi.")).toBeInTheDocument();
    expect(f.calls.some((c) => c.key.startsWith("PATCH"))).toBe(false);
  });

  it("tanpa izin ubah: detail terbuka hanya-baca, tanpa tombol tambah, simpan, atau hapus", async () => {
    setup(PAGE, { [META]: () => jsonResponse(200, demoMeta(false)) });
    fireEvent.click(await screen.findByRole("button", { name: "WH1" }));
    expect(await screen.findByRole("heading", { level: 2, name: "Detail Gudang" })).toBeInTheDocument();
    expect(await screen.findByDisplayValue("Gudang Utama")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Simpan" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Kembali ke daftar/ }));
    expect(await screen.findByRole("button", { name: "WH1" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Baru" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Hapus/ })).toBeNull();
    expect(screen.queryByRole("checkbox", { name: /^Pilih/ })).toBeNull();
  });

  it("menghapus dengan versi terbaru setelah konflik", async () => {
    let version = 3;
    const f = setup(PAGE, {
      [`GET ${API}`]: () => page([{ ...ROW, version, name: `Nama versi ${version}` }]),
      [`DELETE ${API}/${R1}`]: (r) => (r.headers.get("if-match") === '"4"' ? new Response(null, { status: 204 }) : ((version = 4), problem(409, "record.version_conflict"))),
    });
    fireEvent.click(await screen.findByRole("button", { name: "Hapus WH1" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "Hapus" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("diubah");
    await screen.findByText("Nama versi 4"); // daftar sudah dimuat ulang
    fireEvent.click(dialog.getByRole("button", { name: "Hapus" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(f.calls.filter((c) => c.key === `DELETE ${API}/${R1}`).map((c) => c.ifMatch)).toEqual(['"3"', '"4"']);
  });

  it("tautan ke record company lain menjelaskan kemungkinannya", async () => {
    setup(`${PAGE}?id=${R1}`, { [`GET ${API}/${R1}`]: () => problem(404, "record.not_found") });
    expect(await screen.findByText(/milik perusahaan lain/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Kembali ke daftar/ }));
    expect(await screen.findByText("Gudang Utama")).toBeVisible();
  });

  it("tanpa company: model ber-company meminta memilih, model tingkat tenant tetap terbuka", async () => {
    const { unmount } = setup(PAGE, {}, []);
    expect(await screen.findByText(/Pilih perusahaan aktif/)).toBeInTheDocument();
    unmount();
    const meta = demoMeta();
    setup(PAGE, { [META]: () => jsonResponse(200, { ...meta, fields: meta.fields.filter((x) => (x as { key: string }).key !== "company_id") }) }, []);
    expect(await screen.findByText("Gudang Utama")).toBeInTheDocument();
  });

  it("model tak boleh dilihat (404) → pesan tanpa izin", async () => {
    setup(PAGE, { [META]: () => problem(404, "meta.model_unknown") });
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat data ini.")).toBeInTheDocument();
  });
});

describe("Persetujuan di halaman generik", () => {
  const HISTORY = "GET /api/v1/approval/history";
  const approvalMeta = () => {
    const meta = demoMeta();
    const state = (value: string, more = {}) => ({ value, labelKey: `approvals.status.${value}`, tone: "neutral", ...more });
    return {
      ...meta,
      fields: [...meta.fields, { key: "approval_status", labelKey: "approvals.detail.status", type: "select", required: false, readOnly: true, listDefault: true,
        options: ["draft", "pending", "approved"].map((v) => ({ value: v, labelKey: `approvals.status.${v}` })) }],
      workflow: {
        field: "approval_status",
        states: [state("draft"), state("pending", { locked: true }), state("approved")],
        actions: [{ key: "submit", labelKey: "approvals.btn.submit", perm: "demo.item.edit", from: ["draft", "returned"], to: "pending", endpoint: "submit" }],
      },
      panels: [{ key: "approval" }],
    };
  };
  const action = { id: "a1", request_id: "q1", level_no: null, action: "submit", actor_user_id: "u1", actor_name: "Ani", comment: null, created_at: "2026-12-29T03:00:00Z" };
  const open = (status: string, handlers = {}, actions: unknown[] = []) =>
    setup(`${PAGE}?id=${R1}`, {
      [META]: () => jsonResponse(200, approvalMeta()),
      [`GET ${API}`]: () => page([{ ...ROW, approval_status: status }]),
      [`GET ${API}/${R1}`]: () => jsonResponse(200, { ...ROW, approval_status: status }),
      [HISTORY]: () => jsonResponse(200, { document_type: "demo.item", document_id: R1, actions }),
      ...handlers,
    });
  const submit = () => screen.findByRole("button", { name: "Ajukan persetujuan" });

  it("mengajukan versi yang tampil; sesudahnya isian terkunci dan riwayat dimuat", async () => {
    let sent = false;
    const f = open("draft", {
      [`POST ${API}/${R1}/submit`]: () => {
        sent = true;
        return jsonResponse(200, { ...ROW, version: 4, approval_status: "pending" });
      },
      [HISTORY]: () => jsonResponse(200, { document_type: "demo.item", document_id: R1, actions: sent ? [action] : [] }),
    });
    const button = await submit();
    const name = screen.getByDisplayValue("Gudang Utama");
    // Isian yang belum disimpan tidak ikut diajukan, jadi tombolnya menunggu.
    fireEvent.change(name, { target: { value: "Lain" } });
    expect(button).toBeDisabled();
    expect(screen.getByText("Simpan perubahan dulu sebelum mengajukan.")).toBeInTheDocument();
    fireEvent.change(name, { target: { value: "Gudang Utama" } });
    expect(button).toBeEnabled();
    expect(await seriousViolations(f.container)).toEqual([]);
    fireEvent.click(button);
    expect(await screen.findByText("Pengajuan terkirim.")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === `POST ${API}/${R1}/submit`)?.ifMatch).toBe('"3"');
    expect(screen.queryByRole("button", { name: "Ajukan persetujuan" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Simpan" })).not.toBeInTheDocument();
    expect(screen.getByDisplayValue("Gudang Utama")).toBeDisabled();
    expect(await screen.findByText("Diajukan")).toBeInTheDocument();
    expect(f.calls.find((c) => c.key === HISTORY)?.search).toContain("document_type=demo.item");
  });

  it("versi basi: record terbaru dimuat dan pengguna diminta memeriksa", async () => {
    let reads = 0;
    open("draft", {
      [`GET ${API}/${R1}`]: () => jsonResponse(200, { ...ROW, version: 3 + reads, name: reads++ ? "Versi Baru" : "Gudang Utama", approval_status: "draft" }),
      [`POST ${API}/${R1}/submit`]: () => problem(409, "record.version_conflict"),
    });
    fireEvent.click(await submit());
    expect(await screen.findByDisplayValue("Versi Baru")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Versi terbaru sudah dimuat");
  });

  it("yang sudah disetujui tetap bisa diubah, dengan peringatan bahwa persetujuannya gugur", async () => {
    const meta = approvalMeta();
    open("approved", {
      [META]: () => jsonResponse(200, { ...meta, endpoints: { ...meta.endpoints, audit_entity_type: "demo_items" }, panels: [{ key: "audit" }, { key: "approval" }] }),
      [`GET /api/v1/audit/records/demo_items/${R1}`]: () => jsonResponse(200, {
        items: [{ id: "e1", occurred_at: "2026-12-01T03:00:00Z", action: "status_change", entity_type: "demo_items", entity_id: R1, company_id: C1, actor_user_id: null, actor_name: "Ani", source: "ui",
          changes: { approval: "not_required" } },
          { id: "e2", occurred_at: "2026-12-01T02:00:00Z", action: "update", entity_type: "demo_items", entity_id: R1, company_id: C1, actor_user_id: null, actor_name: "Ani", source: "ui",
            changes: { attachment: "deleted" } }],
        next_cursor: null,
      }),
    });
    const panel = await screen.findByRole("complementary", { name: "Riwayat" });
    expect(await within(panel).findByText(/^Langsung disetujui/)).toBeInTheDocument();
    expect(within(panel).getByText("Hapus berkas lampiran")).toBeInTheDocument();
    expect(within(panel).queryByText(/not_required|deleted/)).not.toBeInTheDocument();
    expect(await screen.findByText(/status kembali ke Draft/)).toBeInTheDocument();
    expect(screen.getByDisplayValue("Gudang Utama")).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Ajukan persetujuan" })).not.toBeInTheDocument();
  });
});
