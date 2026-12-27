import { createApiClient } from "@erp/api-client";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { I18nProvider } from "../i18n-context";
import { BRANCH_META_PATH, branchMeta } from "../org/metaFixtures";
import { createApiListDataSource, createApiMetaSource, listQueryParams } from "./api";
import type { ListQuery } from "./datasource";
import { FormView } from "./FormView";
import { ListView } from "./ListView";
import type { ModelMeta, Row } from "./meta";
import { clearMetaCache } from "./metaCache";
import { parseModelMeta } from "./parseMeta";

const C1 = "0192a000-0000-7000-8000-000000000001";
const C2 = "0192a000-0000-7000-8000-000000000002";
const U1 = "0192a000-0000-7000-8000-0000000000a1";
const BR = "/api/v1/org/branches";
const wrap = (ui: React.ReactElement) => render(<I18nProvider>{ui}</I18nProvider>);
const can = () => true;
const branch = (i: number, name = `Cabang ${i}`, companyId = C1) => ({
  id: `0192a000-0000-7000-8000-${String(i).padStart(12, "0")}`,
  version: 1, company_id: companyId, code: `B${i}`, name, address: "", timezone: null,
});

/** Server tiruan `total` baris dengan paging. */
function server(total: number, opts: { failPage?: () => number | null; totalExact?: boolean } = {}) {
  const urls: URL[] = [];
  const companies: (string | null)[] = [];
  const { client } = createApiClient({
    baseUrl: window.location.origin,
    fetch: async (req) => {
      const url = new URL(req.url);
      urls.push(url);
      companies.push(req.headers.get("x-company-id"));
      const page = Number(url.searchParams.get("page"));
      const size = Number(url.searchParams.get("page_size"));
      if (opts.failPage?.() === page) {
        const { parseProblem } = await import("@erp/api-client");
        throw await parseProblem(problem(500, "internal"));
      }
      const items = Array.from({ length: Math.max(0, Math.min(size, total - (page - 1) * size)) }, (_, i) => branch((page - 1) * size + i + 1));
      return jsonResponse(200, { items, page, page_size: size, total, total_exact: opts.totalExact ?? true, has_more: page * size < total });
    },
  });
  const pages = () => urls.map((u) => Number(u.searchParams.get("page")));
  return { client, urls, companies, pages };
}
const model = parseModelMeta(branchMeta());
const source = (client: ReturnType<typeof server>["client"], meta: ModelMeta = model) =>
  createApiListDataSource({ client, meta, companyId: C1 });
const scrollTo = (row: number) => fireEvent.scroll(screen.getByRole("region", { name: "Cabang" }), { target: { scrollTop: row * 41 } });

beforeEach(() => {
  localStorage.clear();
  clearMetaCache();
});
afterEach(() => vi.unstubAllGlobals());

describe("ListView + sumber API", () => {
  it("10.000 baris: < 50 node baris, maks. 10 halaman di memori, scroll ke tengah & akhir", async () => {
    const s = server(10_000);
    let loaded: Row[] = [];
    const most = { rows: 0 };
    wrap(<ListView model={model} dataSource={source(s.client)} can={can}
      onRows={(r) => { loaded = r; most.rows = Math.max(most.rows, r.length); }} />);
    const domRows = () => screen.queryAllByTestId("row").length + screen.queryAllByTestId("pending-row").length;
    expect(await screen.findByText("Cabang 1")).toBeInTheDocument();
    await waitFor(() => expect(s.pages()).toEqual([1, 2])); // prefetch tetangga
    expect(screen.getByRole("table")).toHaveAttribute("aria-rowcount", "10001");
    for (let p = 1; p <= 14; p++) {
      scrollTo((p - 1) * 100 + 10);
      expect(await screen.findByText(`Cabang ${(p - 1) * 100 + 11}`)).toBeInTheDocument();
      expect(domRows()).toBeLessThan(50);
    }
    await waitFor(() => expect(loaded).toHaveLength(1000));
    scrollTo(5000);
    expect(await screen.findByText("Cabang 5001")).toBeInTheDocument();
    expect(screen.getByText("Cabang 5001").closest("tr")).toHaveAttribute("aria-rowindex", "5002");
    expect(domRows()).toBeLessThan(50);
    scrollTo(9990);
    expect(await screen.findByText("Cabang 10000")).toBeInTheDocument();
    expect(domRows()).toBeLessThan(50);
    expect(most.rows).toBeLessThanOrEqual(1000);
    expect(s.pages().every((p) => p <= 100)).toBe(true);
    expect(s.companies.every((c) => c === C1)).toBe(true);
  });

  it("scroll cepat tidak meminta halaman yang hanya dilewati", async () => {
    const s = server(10_000);
    wrap(<ListView model={model} dataSource={source(s.client)} can={can} />);
    await screen.findByText("Cabang 1");
    await waitFor(() => expect(s.pages()).toEqual([1, 2]));
    for (let row = 200; row <= 8000; row += 200) scrollTo(row);
    await screen.findByText("Cabang 8001");
    await new Promise((r) => setTimeout(r, 150));
    expect([...s.pages()].sort((a, b) => a - b)).toEqual([1, 2, 79, 80, 81, 82]);
  });

  it("total tidak eksak ditampilkan sebagai 100000+", async () => {
    wrap(<ListView model={model} dataSource={source(server(100_000, { totalExact: false }).client)} can={can} />);
    expect(await screen.findByText("100000+ data")).toBeInTheDocument();
    expect(screen.getByRole("table")).toHaveAttribute("aria-rowcount", "-1");
  });

  it("halaman gagal: pesan + coba lagi", async () => {
    let fail: number | null = 1;
    const s = server(500, { failPage: () => fail });
    wrap(<ListView model={model} dataSource={source(s.client)} can={can} />);
    const alert = await screen.findByRole("alert");
    fail = 3;
    fireEvent.click(within(alert).getByRole("button", { name: "Coba lagi" }));
    await screen.findByText("Cabang 1");
    scrollTo(200);
    expect(await screen.findByText("Sebagian data gagal dimuat.")).toBeInTheDocument();
    expect(screen.getAllByText("Baris gagal dimuat.").length).toBeGreaterThan(0);
    fail = null;
    fireEvent.click(screen.getByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByText("Cabang 201")).toBeInTheDocument();
    expect(screen.queryByText("Sebagian data gagal dimuat.")).toBeNull();
  });

  it("403 menampilkan pesan izin tanpa coba lagi; plan.read_only bukan soal izin", async () => {
    const { ApiError } = await import("@erp/api-client");
    const src = (code: string) => ({ fetchPage: () => Promise.reject(new ApiError({ status: 403, code })) });
    const { unmount } = wrap(<ListView model={model} dataSource={src("permission.denied")} can={can} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("tidak memiliki izin");
    expect(screen.queryByRole("button", { name: "Coba lagi" })).toBeNull();
    unmount();
    wrap(<ListView model={model} dataSource={src("plan.read_only")} can={can} />);
    expect(await screen.findByRole("button", { name: "Coba lagi" })).toBeInTheDocument();
  });

  it("header hanya bisa diklik bila sortable; urutan dikirim sebagai sort=-key", async () => {
    const s = server(3);
    wrap(<ListView model={model} dataSource={source(s.client)} can={can} />);
    await screen.findByText("Cabang 1");
    const name = screen.getByRole("columnheader", { name: "Nama" });
    expect(within(name).queryByRole("button")).toBeNull();
    const code = within(screen.getByRole("columnheader", { name: "Kode" })).getByRole("button");
    fireEvent.click(code);
    await waitFor(() => expect(s.urls.at(-1)?.searchParams.get("sort")).toBe("code"));
    fireEvent.click(code);
    await waitFor(() => expect(s.urls.at(-1)?.searchParams.get("sort")).toBe("-code"));
  });

  it("centang header hanya memilih baris yang sudah dimuat", async () => {
    wrap(<ListView model={model} dataSource={source(server(1000).client)} can={can} />);
    await screen.findByText("Cabang 1");
    await waitFor(() => expect(screen.getByRole("table")).toHaveAttribute("aria-busy", "false"));
    fireEvent.click(screen.getByLabelText("Pilih semua baris yang sudah dimuat"));
    expect(screen.getByText("200 dipilih")).toBeInTheDocument();
  });
});

const rich = (): ModelMeta =>
  parseModelMeta({
    meta_version: 9, key: "org.thing", labelKey: "model.org.branch", pluralLabelKey: "model.org.branch.plural",
    somethingNew: { a: 1 }, panels: [{ key: "x" }],
    actions: { create: true, edit: false, approve: "yes" },
    endpoints: { base: "/org/things", evil: "//attacker.example/x" },
    fields: [
      { key: "q", labelKey: "field.org.branch.code", type: "text", listDefault: true, filterable: true, sortable: true, searchable: true, filterOps: ["eq", "contains"], future: true },
      { key: "geo", labelKey: "field.org.branch.name", type: "geopoint", listDefault: true, filterable: true, sortable: true, filterOps: ["eq"] },
      { key: "kind", labelKey: "field.org.branch.address", type: "select", filterable: true, groupable: true, filterOps: ["eq", "in"], options: [{ value: "a", label: { id: "<b>A</b>", en: "A" } }, { bad: 1 }] },
      { key: "flag", labelKey: "field.org.branch.name", type: "boolean", filterable: true, filterOps: ["eq"] },
      { key: "n", labelKey: "field.org.branch.name", type: "number", filterable: true, filterOps: ["eq", "gt"] },
      { key: "d", labelKey: "field.org.branch.name", type: "date", filterable: true, filterOps: ["eq"] },
      { key: "owner", labelKey: "field.org.branch.name", type: "reference", filterable: true, filterOps: ["eq"], ref: { model: "org.x", labelField: "name" } },
      { key: "cf.note", label: { id: "<img src=x onerror=alert(1)>", en: "Note" }, type: "text", custom: true, listDefault: true, filterable: true, filterOps: ["eq"] },
      "rubbish",
      { type: "text" },
    ],
  });

describe("metadata dari server", () => {
  it("kunci tak dikenal diabaikan; tipe tak dikenal = teks read-only; path tak aman dibuang", () => {
    const m = rich();
    expect(m).not.toHaveProperty("somethingNew");
    expect(m.fields.map((f) => f.key)).toEqual(["q", "geo", "kind", "flag", "n", "d", "owner", "cf.note"]);
    expect(m.fields[1]).toMatchObject({ type: "text", readOnly: true, filterable: false });
    expect(m.fields[0]).not.toHaveProperty("future");
    expect(m.endpoints).toEqual({ base: "/org/things" });
    expect(m.actions).toEqual({ create: true, edit: false, approve: false });
    expect(() => parseModelMeta("<html>")).toThrow();
  });

  it("label kustom berisi markup dirender sebagai teks (list & form), tipe tak dikenal disabled", async () => {
    const m = rich();
    const { container, unmount } = wrap(<ListView model={m} dataSource={{ fetchPage: async () => ({ rows: [{ id: "1", geo: "1,2", kind: "a" }], total: 1 }) }} can={can} />);
    expect(await screen.findByText("1,2")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "<img src=x onerror=alert(1)>" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "<b>A</b>" })).toBeInTheDocument();
    expect(container.querySelector("img, b")).toBeNull();
    unmount();
    const form = wrap(<FormView model={m} can={can} initial={{ id: "1", geo: "1,2" }} />);
    expect(screen.getByLabelText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(screen.getByDisplayValue("1,2")).toBeDisabled();
    expect(form.container.querySelector("img")).toBeNull();
  });

  it("grammar query: nama param & operator persis, nilai/field tak sah dibuang", () => {
    const q: ListQuery = {
      page: 3, pageSize: 500, search: "  ab  ", sort: { key: "q", dir: "desc" }, groupBy: "kind",
      filters: { q: " x y ", kind: "a", flag: "true", n: "1.5", d: "2026-12-01", owner: U1, "cf.note": "z", geo: "1", gone: "1" },
    };
    expect(listQueryParams(rich(), q, 2)).toEqual({
      page: 3, page_size: 200, q: "ab", sort: "-q", group_by: "kind",
      "filter[q][contains]": "x y", "filter[kind][eq]": "a", "filter[flag][eq]": "true",
      "filter[n][eq]": "1.5", "filter[d][eq]": "2026-12-01", "filter[owner][eq]": U1, "filter[cf.note][eq]": "z",
    });
    const stale: ListQuery = {
      page: 1, pageSize: 100, search: "a", sort: { key: "kind", dir: "asc" }, groupBy: "q",
      filters: { kind: "zzz", flag: "maybe", n: "1.", d: "kemarin", owner: "bukan-uuid", q: "  " },
    };
    expect(listQueryParams(rich(), stale, 2)).toEqual({ page: 1, page_size: 100 });
  });

  it("query string di kabel + X-Company-Id", async () => {
    const s = server(1);
    await source(s.client).fetchPage({ page: 1, pageSize: 100, search: "a&b", filters: {}, sort: { key: "code", dir: "desc" } });
    expect(s.urls[0]!.pathname).toBe(BR);
    expect([...s.urls[0]!.searchParams]).toEqual([["company_id", C1], ["page", "1"], ["page_size", "100"], ["q", "a&b"], ["sort", "-code"]]);
    expect(s.companies[0]).toBe(C1);
    await createApiListDataSource({ client: s.client, meta: rich(), companyId: C1 })
      .fetchPage({ page: 1, pageSize: 100, search: "", filters: { q: "x" }, sort: null });
    expect(s.urls[1]!.searchParams.get("filter[q][contains]")).toBe("x");
  });

  it("ETag: 304 memakai cache memori; cache dibuang → tanpa If-None-Match", async () => {
    const seen: (string | null)[] = [];
    const { client } = createApiClient({
      baseUrl: window.location.origin,
      fetch: async (req) => {
        const tag = req.headers.get("if-none-match");
        seen.push(tag);
        expect(req.headers.get("x-company-id")).toBeTruthy();
        const { parseProblem } = await import("@erp/api-client");
        if (tag === 'W/"v1"') throw await parseProblem(new Response(null, { status: 304 }));
        const res = jsonResponse(200, branchMeta());
        res.headers.set("etag", 'W/"v1"');
        return res;
      },
    });
    const meta = createApiMetaSource(client);
    const first = await meta.get("org.branch", { tenantId: "t1", companyId: C1 });
    expect(await meta.get("org.branch", { tenantId: "t1", companyId: C1 })).toBe(first);
    await meta.get("org.branch", { tenantId: "t1", companyId: C2 }); // company lain: kunci lain
    await meta.get("org.branch", { tenantId: "t2", companyId: C1 }); // tenant lain
    clearMetaCache();
    await meta.get("org.branch", { tenantId: "t1", companyId: C1 });
    expect(seen).toEqual([null, 'W/"v1"', null, null, null]);
    expect(localStorage.length).toBe(0);
  });
});

/** Aplikasi penuh di `/org/branches` dengan dua company. */
function app(handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}) {
  const company = (id: string, legal_name: string) => ({ id, code: legal_name, legal_name });
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => jsonResponse(200, { items: [company(C1, "PT Satu"), company(C2, "PT Dua")], has_more: false }),
    [BRANCH_META_PATH]: () => jsonResponse(200, branchMeta()),
    [`GET ${BR}`]: (r) => {
      const c = r.headers.get("x-company-id")!;
      return jsonResponse(200, { items: [branch(1, c === C1 ? "Cabang Satu" : "Cabang Dua", c)], total: 1, has_more: false });
    },
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/org/branches");
  render(<App />);
  return f;
}

describe("halaman Cabang dengan metadata", () => {
  it("304 dari server saat halaman dibuka lagi tetap menampilkan data", async () => {
    let n = 0;
    app({
      [BRANCH_META_PATH]: (r) => {
        n++;
        if (r.headers.get("if-none-match") === 'W/"e"') return new Response(null, { status: 304 });
        const res = jsonResponse(200, branchMeta());
        res.headers.set("etag", 'W/"e"');
        return res;
      },
    });
    await screen.findByText("Cabang Satu");
    window.history.pushState(null, "", "/");
    fireEvent.popState(window);
    await waitFor(() => expect(screen.queryByText("Cabang Satu")).toBeNull());
    window.history.pushState(null, "", "/org/branches");
    fireEvent.popState(window);
    expect(await screen.findByText("Cabang Satu")).toBeInTheDocument();
    expect(n).toBe(2);
  });

  it("actions false: tanpa tombol ubah/hapus dan tanpa form", async () => {
    app({ [BRANCH_META_PATH]: () => jsonResponse(200, branchMeta(false)) });
    await screen.findByText("Cabang Satu");
    expect(screen.queryByRole("button", { name: /^(Ubah|Hapus) B1$/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Simpan" })).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Aksi" })).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Perusahaan" })).toBeNull();
  });

  it("meta gagal: pesan + coba lagi; tanpa izin lihat: pesan izin", async () => {
    let n = 0;
    app({ [BRANCH_META_PATH]: () => (n++ === 0 ? problem(500, "internal") : jsonResponse(200, branchMeta())) });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Gagal memuat cabang.");
    fireEvent.click(within(alert).getByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByText("Cabang Satu")).toBeInTheDocument();
  });

  it("404 meta.model_unknown = tanpa izin", async () => {
    app({ [BRANCH_META_PATH]: () => problem(404, "meta.model_unknown") });
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat cabang.")).toBeInTheDocument();
  });

  it("ganti company memuat ulang meta & data; respons lama yang terlambat diabaikan", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    let held = 0;
    const f = app({
      [BRANCH_META_PATH]: (r) => jsonResponse(200, branchMeta(r.headers.get("x-company-id") === C2)),
      [`GET ${BR}`]: async (r) => {
        const c = r.headers.get("x-company-id")!;
        if (c === C1) {
          held++;
          await gate;
        }
        return jsonResponse(200, { items: [branch(1, c === C1 ? "Cabang Satu" : "Cabang Dua", c)], total: 1, has_more: false });
      },
    });
    await waitFor(() => expect(held).toBe(1));
    fireEvent.change(await screen.findByLabelText("Perusahaan"), { target: { value: C2 } });
    expect(await screen.findByText("Cabang Dua")).toBeInTheDocument();
    release();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText("Cabang Satu")).toBeNull();
    expect(screen.getByRole("button", { name: "Ubah B1" })).toBeInTheDocument(); // meta company baru
    expect(f.calls.filter((c) => c.key === BRANCH_META_PATH)).toHaveLength(2);
  });
});
