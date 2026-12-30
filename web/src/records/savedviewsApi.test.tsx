import { createApiClient } from "@erp/api-client";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { I18nProvider } from "../i18n-context";
import { createMemoryDataSource } from "./datasource";
import { customerModel, generateCustomers } from "./demo";
import { ListView } from "./ListView";
import { createApiSavedViewStore } from "./savedViews";

const session = vi.hoisted(() => ({ auth: null as unknown }));
vi.mock("../auth/AuthProvider", () => ({ useOptionalAuth: () => session.auth }));

/** Tanpa field relasi: lookup-nya butuh metadata model lain. */
const model = { ...customerModel, fields: customerModel.fields.filter((f) => f.type !== "reference") };
const COMPANY = "c1";
const MODEL = customerModel.key;
const LEGACY = `erp.user.${TOKEN.user.id}.t1.views.${MODEL}`;
const definition = (over: object = {}) => ({ search: "", filters: {}, sort: null, columns: ["name"], groupBy: null, ...over });
const local = (name: string, over: object = {}) => ({ name, ...definition(), ...over });

interface Item { id: string; model: string; name: string; definition: ReturnType<typeof definition>; is_default: boolean; version: number }

/** Server saved view tiruan: nama unik (tanpa beda huruf besar/kecil), satu default. */
function server(seed: Partial<Item>[] = [], over: Parameters<typeof mockApi>[0] = {}) {
  let items: Item[] = seed.map((v, i) => ({ id: `s${i}`, model: MODEL, name: `S${i}`, definition: definition(), is_default: false, version: 1, ...v }));
  const handlers: Parameters<typeof mockApi>[0] = {
    "GET /api/v1/views": () => jsonResponse(200, { items }),
    "POST /api/v1/views": async (r) => {
      const body = (await r.clone().json()) as Omit<Item, "id" | "version">;
      if (items.some((v) => v.name.toLowerCase() === body.name.toLowerCase())) return problem(409, "view.name_conflict");
      if (body.is_default) items = items.map((v) => ({ ...v, is_default: false }));
      const item = { ...body, id: `n${items.length}`, version: 1 };
      items = [...items, item];
      return jsonResponse(201, item);
    },
  };
  for (const id of ["s0", "s1", "n0", "n1"]) {
    handlers[`DELETE /api/v1/views/${id}`] = () => {
      items = items.filter((v) => v.id !== id);
      return jsonResponse(204);
    };
    handlers[`PUT /api/v1/views/${id}/default`] = () => {
      items = items.map((v) => ({ ...v, is_default: v.id === id }));
      return jsonResponse(200, items.find((v) => v.id === id));
    };
    handlers[`DELETE /api/v1/views/${id}/default`] = () => {
      items = items.map((v) => (v.id === id ? { ...v, is_default: false } : v));
      return jsonResponse(200, items.find((v) => v.id === id));
    };
  }
  const f = mockApi({ ...handlers, ...over });
  const { client } = createApiClient({ baseUrl: window.location.origin, fetch: f });
  const count = (key: string) => f.calls.filter((c) => c.key === key).length;
  return { client, calls: f.calls, count, names: () => items.map((v) => v.name), items: () => items };
}

const store = (s: ReturnType<typeof server>) => createApiSavedViewStore({ client: s.client, model: MODEL, companyId: COMPANY, legacyKey: LEGACY });

beforeEach(() => localStorage.clear());

describe("store saved view di server", () => {
  it("memetakan definisi dan memakai endpoint simpan/hapus/default", async () => {
    const s = server([{ name: "A", definition: definition({ search: "x" }), is_default: true }]);
    const views = store(s);
    const [a] = await views.list();
    expect(a).toMatchObject({ id: "s0", name: "A", search: "x", columns: ["name"], isDefault: true });
    expect(s.calls[0]!.search).toBe(`?model=${MODEL}`);
    await views.save(local("B"));
    expect(s.calls.at(-1)!.body).toEqual({ model: MODEL, name: "B", definition: definition(), is_default: false });
    await views.setDefault(a!, false);
    await views.setDefault(a!, true);
    await views.remove(a!);
    expect(s.calls.slice(-3).map((c) => c.key)).toEqual(["DELETE /api/v1/views/s0/default", "PUT /api/v1/views/s0/default", "DELETE /api/v1/views/s0"]);
    expect(s.names()).toEqual(["B"]);
  });

  it("migrasi sekali: unggah tampilan lokal, lewati duplikat, hapus kunci", async () => {
    localStorage.setItem(LEGACY, JSON.stringify([local("sama"), local("Baru", { isDefault: true })]));
    const s = server([{ name: "Sama" }]);
    const views = store(s);
    expect((await views.list()).map((v) => v.name)).toEqual(["Sama", "Baru"]);
    expect(s.items()[1]!.is_default).toBe(true);
    expect(localStorage.getItem(LEGACY)).toBeNull();
    await views.list();
    expect(s.count("POST /api/v1/views")).toBe(2);
  });

  it("default di server tidak ditimpa tampilan lama", async () => {
    localStorage.setItem(LEGACY, JSON.stringify([local("Lama", { isDefault: true })]));
    const s = server([{ name: "Kini", is_default: true }]);
    await store(s).list();
    expect(s.items().map((v) => v.is_default)).toEqual([true, false]);
  });

  it("gagal sementara: sisanya tetap lokal dan diunggah lain kali; batas dibuang", async () => {
    localStorage.setItem(LEGACY, JSON.stringify([local("Penuh"), local("Nanti")]));
    let n = 0;
    const s = server([], { "POST /api/v1/views": () => (n++ === 0 ? problem(409, "view.limit_reached") : problem(403, "plan.read_only")) });
    await expect(store(s).list()).resolves.toEqual([]);
    expect(JSON.parse(localStorage.getItem(LEGACY)!)).toMatchObject([{ name: "Nanti" }]);
  });
});

describe("ListView + saved view server", () => {
  const rows = generateCustomers(50);
  const base = createMemoryDataSource(model, rows);
  const open = (s: ReturnType<typeof server>) => {
    const searches: string[] = [];
    const dataSource = { ...base, fetchPage: (q: Parameters<typeof base.fetchPage>[0]) => (searches.push(q.search), base.fetchPage(q)) };
    session.auth = { api: s.client, user: TOKEN.user, activeTenantId: "t1" };
    const view = render(
      <I18nProvider>
        <ListView model={model} dataSource={dataSource} can={() => true} companyId={COMPANY} debounceMs={5} />
      </I18nProvider>,
    );
    return { ...view, searches };
  };
  const button = (name: string) => screen.queryByRole("button", { name });
  const save = (name: string) => {
    fireEvent.change(screen.getByLabelText("Nama tampilan"), { target: { value: name } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan tampilan saat ini" }));
  };

  it("default diterapkan sebelum baris pertama diminta", async () => {
    const { searches } = open(server([{ name: "A", definition: definition({ search: "Pelanggan 1" }), is_default: true }]));
    expect(screen.getByText("Memuat…", { selector: "details p" })).toBeInTheDocument();
    await screen.findAllByTestId("row");
    expect(screen.getByRole("searchbox")).toHaveValue("Pelanggan 1");
    expect(searches).toEqual(["Pelanggan 1"]);
  });

  it("simpan, default, lepas default, hapus: daftar dimuat ulang", async () => {
    const s = server();
    open(s);
    await screen.findByText("Belum ada tampilan tersimpan.");
    save("A");
    await waitFor(() => expect(button("Terapkan tampilan A")).toBeInTheDocument());
    expect(screen.getByLabelText("Nama tampilan")).toHaveValue("");
    const toggle = () => screen.getByRole("button", { name: "Jadikan A default" });
    fireEvent.click(toggle());
    await waitFor(() => expect(toggle()).toHaveAttribute("aria-pressed", "true"));
    await waitFor(() => expect(toggle()).toBeEnabled());
    fireEvent.click(toggle());
    await waitFor(() => expect(toggle()).toHaveAttribute("aria-pressed", "false"));
    await waitFor(() => expect(toggle()).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Hapus tampilan A" }));
    await waitFor(() => expect(button("Terapkan tampilan A")).toBeNull());
    await waitFor(() => expect(s.count("GET /api/v1/views")).toBe(5));
  });

  it.each([
    ["view.name_conflict", "Tampilan dengan nama ini sudah ada."],
    ["view.limit_reached", "Batas 50 tampilan"],
    ["plan.read_only", "Langganan tidak aktif"],
  ])("galat simpan %s ditampilkan, nama tidak hilang", async (code, text) => {
    open(server([], { "POST /api/v1/views": () => problem(code === "plan.read_only" ? 403 : 409, code) }));
    await screen.findByText("Belum ada tampilan tersimpan.");
    save("A");
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.getByLabelText("Nama tampilan")).toHaveValue("A");
  });

  it("daftar gagal dimuat: baris tetap tampil, pesan + coba lagi", async () => {
    let n = 0;
    const s = server([], { "GET /api/v1/views": () => (n++ === 0 ? problem(500, "x.y") : jsonResponse(200, { items: [] })) });
    open(s);
    await screen.findAllByTestId("row");
    fireEvent.click(await screen.findByRole("button", { name: "Coba lagi" }));
    await screen.findByText("Belum ada tampilan tersimpan.");
  });
});
