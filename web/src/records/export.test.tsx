import { createApiClient, parseProblem } from "@erp/api-client";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse, problem } from "../auth/test-utils";
import { I18nProvider } from "../i18n-context";
import { branchMeta } from "../org/metaFixtures";
import { seriousViolations } from "../axe";
import { createApiListDataSource } from "./api";
import { ListView } from "./ListView";
import { parseModelMeta } from "./parseMeta";

const C1 = "0192a000-0000-7000-8000-000000000001";
const meta = (allowed: boolean) => {
  const raw = branchMeta() as { actions: Record<string, boolean>; fields: unknown[] };
  const fields = [...raw.fields, { key: "npwp", labelKey: "field.org.company.npwp", type: "text", listDefault: true, exportable: false }];
  return parseModelMeta({ ...raw, fields, actions: { ...raw.actions, export: allowed } });
};

function setup(allowed = true, answer: () => Response = () => new Response("isi", { headers: { "Content-Disposition": 'attachment; filename="org-branch-20261228.csv"' } })) {
  const exports: { url: URL; company: string | null }[] = [];
  const { client } = createApiClient({
    baseUrl: window.location.origin,
    fetch: async (req) => {
      const url = new URL(req.url);
      if (!url.pathname.endsWith("/export")) {
        return jsonResponse(200, { items: [{ id: "b1", version: 1, company_id: C1, code: "B1", name: "Cabang 1" }], page: 1, page_size: 100, total: 1, total_exact: true, has_more: false });
      }
      exports.push({ url, company: req.headers.get("x-company-id") });
      const r = answer();
      if (!r.ok) throw await parseProblem(r);
      return r;
    },
  });
  const model = meta(allowed);
  const view = render(
    <I18nProvider>
      <ListView model={model} can={() => true} dataSource={createApiListDataSource({ client, meta: model, companyId: C1, minQ: 1 })} debounceMs={0} />
    </I18nProvider>,
  );
  return { exports, view };
}

describe("Ekspor daftar", () => {
  const downloads: { name: string; href: string }[] = [];
  beforeEach(() => {
    localStorage.clear();
    downloads.length = 0;
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:x"), revokeObjectURL: vi.fn() }));
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push({ name: this.download, href: this.href });
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("mengirim pencarian, urutan, dan kolom yang tampil, tanpa paging, lalu mengunduh berkas", async () => {
    const { exports, view } = setup();
    await screen.findByText("Cabang 1");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "cab" } });
    fireEvent.click(screen.getByRole("button", { name: "Kode" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Perusahaan" })); // tambah kolom
    fireEvent.click(screen.getByText("Ekspor"));
    expect(await seriousViolations(view.container)).toEqual([]);
    expect(screen.getByText("Tidak ikut diekspor: NPWP.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("columnheader", { name: /Kode/ })).toHaveAttribute("aria-sort", "ascending"));
    await new Promise((r) => setTimeout(r, 20)); // debounce pencarian
    fireEvent.click(screen.getByRole("button", { name: "CSV (.csv)" }));
    await waitFor(() => expect(downloads).toEqual([{ name: "org-branch-20261228.csv", href: "blob:x" }]));
    expect(Object.fromEntries(exports[0]!.url.searchParams)).toEqual({ q: "cab", sort: "code", format: "csv", columns: "company_id,code,name" });
    expect(exports[0]!.url.pathname).toBe("/api/v1/org/branches/export");
    expect(exports[0]!.company).toBe(C1);
    await waitFor(() => expect(screen.getByText("Ekspor").closest("details")).not.toHaveAttribute("open"));
  });

  it("melebihi batas baris: pesan dari katalog dan tidak ada unduhan", async () => {
    setup(true, () => problem(422, "export.too_many_rows"));
    await screen.findByText("Cabang 1");
    fireEvent.click(screen.getByText("Ekspor"));
    fireEvent.click(screen.getByRole("button", { name: "Excel (.xlsx)" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Ekspor dibatasi 10.000 baris");
    expect(downloads).toEqual([]);
    expect(screen.getByRole("button", { name: "Excel (.xlsx)" })).toBeEnabled();
  });

  it("tanpa izin ekspor: tombol tidak tampil", async () => {
    setup(false);
    await screen.findByText("Cabang 1");
    expect(screen.queryByText("Ekspor")).not.toBeInTheDocument();
  });
});
