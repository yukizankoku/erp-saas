import { createApiClient, parseProblem } from "@erp/api-client";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse, problem } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import { I18nProvider } from "../i18n-context";
import { branchMeta } from "../org/metaFixtures";
import { createApiListDataSource } from "./api";
import type { ImportReport } from "./datasource";
import { MAX_IMPORT_BYTES } from "./ImportDialog";
import { ListView } from "./ListView";
import { parseModelMeta } from "./parseMeta";

const C1 = "0192a000-0000-7000-8000-000000000001";
const COLUMNS: ImportReport["columns"] = [
  { key: "code", label: "Kode", required: true, index: 0 },
  { key: "name", label: "Nama", required: true, index: 1 },
  { key: "timezone", label: "Zona waktu", required: false, index: null },
];
const report = (over: Partial<ImportReport> = {}): ImportReport => ({
  dry_run: true, mode: "all_or_nothing", applied: false, total: 2, created: 1, updated: 1, failed: 0, stopped: null,
  header: ["Kode", "Nama", "Zona"], columns: COLUMNS, missing: [], sample: [["B1", "Cabang 1", "Asia/Jakarta"], ["B2", null, null]],
  issues: [], issues_truncated: false, ...over,
});
const FAILED = report({ created: 1, updated: 0, failed: 1, issues: [{ row: 3, column: "name", code: "required", msg: "Field ini wajib diisi." }] });

interface Call {
  path: string;
  query: Record<string, string>;
  map: string[];
  company: string | null;
  type: string | null;
  size: number;
}

function setup(answers: (() => Response)[] = [], allowed = true) {
  const calls: Call[] = [];
  let lists = 0;
  const { client } = createApiClient({
    baseUrl: window.location.origin,
    fetch: async (req) => {
      const url = new URL(req.url);
      if (!url.pathname.includes("/import")) {
        lists += 1;
        return jsonResponse(200, { items: [{ id: "b1", version: 1, company_id: C1, code: "B1", name: "Cabang 1" }], page: 1, page_size: 100, total: 1, total_exact: true, has_more: false });
      }
      const query = Object.fromEntries([...url.searchParams].filter(([k]) => k !== "map"));
      calls.push({
        path: url.pathname, query, map: url.searchParams.getAll("map"), company: req.headers.get("x-company-id"),
        type: req.headers.get("content-type"), size: req.method === "POST" ? (await req.arrayBuffer()).byteLength : 0,
      });
      const r = answers.shift()!();
      if (!r.ok) throw await parseProblem(r);
      return r;
    },
  });
  const raw = branchMeta() as { actions: Record<string, boolean> };
  const model = parseModelMeta({ ...raw, actions: { ...raw.actions, import: allowed } });
  const onImported = vi.fn();
  render(
    <I18nProvider>
      <ListView model={model} can={() => true} dataSource={createApiListDataSource({ client, meta: model, companyId: C1, minQ: 1 })} debounceMs={0} onImported={onImported} />
    </I18nProvider>,
  );
  return { calls, onImported, lists: () => lists };
}

const ok = (r: ImportReport) => () => jsonResponse(200, r);
const FILE = new File(["Kode,Nama\nB1,Cabang 1\n"], "cabang.csv", { type: "text/csv" });

async function openDialog() {
  await screen.findByText("Cabang 1");
  fireEvent.click(screen.getByRole("button", { name: "Impor" }));
  return screen.findByRole("dialog");
}
const pick = (file: File) => fireEvent.change(screen.getByLabelText("Berkas Excel atau CSV"), { target: { files: [file] } });

describe("Impor daftar", () => {
  const downloads: string[] = [];
  beforeEach(() => {
    localStorage.clear();
    downloads.length = 0;
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:x"), revokeObjectURL: vi.fn() }));
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download);
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("memeriksa dulu, lalu menyimpan dengan pemetaan yang sama dan memuat ulang daftar", async () => {
    const { calls, onImported, lists } = setup([ok(report()), ok(report({ dry_run: false, applied: true }))]);
    const dialog = await openDialog();
    pick(FILE);
    expect(await screen.findByText("2 baris diperiksa: 1 akan dibuat, 1 akan diperbarui, 0 bermasalah.")).toBeInTheDocument();
    expect(await seriousViolations(dialog)).toEqual([]);
    expect(within(dialog).getByText("B1 · B2")).toBeInTheDocument();
    expect(onImported).not.toHaveBeenCalled();
    const before = lists();
    fireEvent.click(screen.getByRole("button", { name: "Impor 2 data" }));
    expect(await screen.findByText("Impor selesai: 1 dibuat, 1 diperbarui, 0 dilewati.")).toBeInTheDocument();
    expect(calls).toEqual([
      { path: "/api/v1/org/branches/import", query: { dry_run: "true", mode: "all_or_nothing" }, map: [], company: C1, type: "application/octet-stream", size: FILE.size },
      { path: "/api/v1/org/branches/import", query: { dry_run: "false", mode: "all_or_nothing" }, map: ["0:code", "1:name"], company: C1, type: "application/octet-stream", size: FILE.size },
    ]);
    expect(onImported).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(lists()).toBeGreaterThan(before));
    fireEvent.click(screen.getByRole("button", { name: "Tutup" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("baris bermasalah: tidak bisa disimpan kecuali dilewati; daftar masalah bisa diunduh", async () => {
    const { calls } = setup([
      ok(FAILED),
      () => new Response("isi", { headers: { "Content-Disposition": 'attachment; filename="org-branch-errors-20261228.xlsx"' } }),
      ok({ ...FAILED, dry_run: false, applied: true, mode: "skip_errors" }),
    ]);
    const dialog = await openDialog();
    pick(FILE);
    expect(await screen.findByText("Field ini wajib diisi.")).toBeInTheDocument();
    expect(await seriousViolations(dialog)).toEqual([]);
    const run = screen.getByRole("button", { name: "Impor 1 data" });
    expect(run).toBeDisabled();
    expect(screen.getByText(/Belum bisa disimpan/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Unduh daftar masalah" }));
    await waitFor(() => expect(downloads).toEqual(["org-branch-errors-20261228.xlsx"]));
    expect(calls[1]!.query).toEqual({ dry_run: "true", mode: "all_or_nothing", result: "error_file" });
    fireEvent.click(screen.getByRole("radio", { name: "Lewati baris itu, simpan sisanya" }));
    await waitFor(() => expect(run).toBeEnabled());
    expect(screen.queryByText(/Belum bisa disimpan/)).not.toBeInTheDocument();
    fireEvent.click(run);
    expect(await screen.findByText("Impor selesai: 1 dibuat, 0 diperbarui, 1 dilewati.")).toBeInTheDocument();
    expect(calls[2]!.query).toEqual({ dry_run: "false", mode: "skip_errors" });
  });

  it("mengubah pemetaan wajib diperiksa lagi; satu field hanya untuk satu kolom", async () => {
    const unknown = report({ total: 2, created: 0, updated: 0, header: ["A", "Nama", "Zona"], missing: ["code"], columns: COLUMNS.map((c) => (c.key === "code" ? { ...c, index: null } : c)) });
    const { calls } = setup([ok(unknown), ok(report())]);
    await openDialog();
    pick(FILE);
    expect(await screen.findByText("Pilih kolom untuk Kode agar baris bisa diperiksa.")).toBeInTheDocument();
    expect(screen.getByText("Wajib untuk data baru, tetapi belum dipetakan: Kode.")).toBeInTheDocument();
    const again = screen.getByRole("button", { name: "Periksa lagi" });
    expect(again).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Field tujuan untuk Zona"), { target: { value: "name" } });
    expect(screen.getByLabelText("Field tujuan untuk Nama")).toHaveValue("");
    fireEvent.change(screen.getByLabelText("Field tujuan untuk A"), { target: { value: "code" } });
    fireEvent.click(again);
    expect(await screen.findByRole("button", { name: "Impor 2 data" })).toBeInTheDocument();
    expect(calls[1]!.map).toEqual(["0:code", "2:name"]);
  });

  it("hasil berubah saat menyimpan: tidak ada yang tersimpan dan pengguna diberi tahu", async () => {
    const { onImported } = setup([ok(report()), ok({ ...FAILED, dry_run: false })]);
    await openDialog();
    pick(FILE);
    fireEvent.click(await screen.findByRole("button", { name: "Impor 2 data" }));
    expect(await screen.findByText(/Tidak ada yang disimpan karena data berubah/)).toBeInTheDocument();
    expect(onImported).not.toHaveBeenCalled();
  });

  it("berkas ditolak server, terlalu besar, atau pemeriksaan terhenti", async () => {
    const { calls } = setup([() => problem(422, "imx.zip_bomb"), ok(report({ stopped: "time" }))]);
    await openDialog();
    pick(FILE);
    expect(await screen.findByRole("alert")).toHaveTextContent("strukturnya tidak aman");
    const big = new File(["x"], "besar.xlsx");
    Object.defineProperty(big, "size", { value: MAX_IMPORT_BYTES + 1 });
    pick(big);
    expect(screen.getByRole("alert")).toHaveTextContent("Maksimal 4 MB");
    expect(calls).toHaveLength(1);
    pick(FILE);
    expect(await screen.findByText(/terlalu besar untuk diproses sekaligus/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Impor 2 data" })).toBeDisabled();
  });

  it("mengunduh template", async () => {
    const { calls } = setup([() => new Response("isi", { headers: { "Content-Disposition": 'attachment; filename="org-branch-template.xlsx"' } })]);
    await openDialog();
    fireEvent.click(screen.getByRole("button", { name: "Unduh template" }));
    await waitFor(() => expect(downloads).toEqual(["org-branch-template.xlsx"]));
    expect(calls[0]!.path).toBe("/api/v1/org/branches/import/template");
  });

  it("tanpa izin impor: tombol tidak tampil", async () => {
    setup([], false);
    await screen.findByText("Cabang 1");
    expect(screen.queryByRole("button", { name: "Impor" })).not.toBeInTheDocument();
  });
});
