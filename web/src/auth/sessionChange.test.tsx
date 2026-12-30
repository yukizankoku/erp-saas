import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { activeCompanyKey, readActiveCompany, writeActiveCompany } from "../company/companyStore";
import { I18nProvider } from "../i18n-context";
import { warehouseMeta } from "../org/metaFixtures";
import { RouterProvider } from "../router";
import { AuthProvider, useAuth } from "./AuthProvider";
import type { AuthValue } from "./AuthProvider";
import { readLastTenant, writeLastTenant } from "./tenantStore";
import { jsonResponse, mockApi, problem, TOKEN } from "./test-utils";

/** Halaman dirakit ulang saat sesi berganti, jadi elemen dicari lagi sampai tampilannya tenang. */
const shows = (find: () => HTMLElement) => waitFor(() => expect(find()).toBeInTheDocument());

/** ADR 0006: cookie sesi dipakai bersama semua tab, jadi pengguna di tab ini bisa berganti sewaktu-waktu (#349). */
const T1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const T2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const ME = "PATCH /api/v1/auth/me";
const CONFIRM = "POST /api/v1/attachments/f1/confirm";
const jwt = (claims: object) => `h.${btoa(JSON.stringify(claims))}.s`;
const ANI = { ...TOKEN, access_token: jwt({ sub: "ani", tid: T1 }) };
const BENI = { ...TOKEN, access_token: jwt({ sub: "beni", tid: T1 }), user: { ...TOKEN.user, id: "22222222-2222-4222-8222-222222222222", full_name: "Beni Baru" } };
const TENANT = [{ tenant_id: T1, name: "PT Satu" }];
const TENANTS = [...TENANT, { tenant_id: T2, name: "PT Dua" }];
const MENU = [{ key: "demo.item", label: "menu.org.warehouse", module: "demo", icon: "box", order: 1, route: "/demo/items", model: "demo.item", children: [] }];
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length });

type Handlers = Parameters<typeof mockApi>[0];
/** Jawaban yang ditahan sampai test melepasnya. */
function hold() {
  let release: (r: Response) => void = () => {};
  const answer = new Promise<Response>((done) => { release = done; });
  return { answer: () => answer, release: (r: Response) => act(async () => { release(r); await new Promise((x) => setTimeout(x, 10)); }) };
}
const byBeni = (r: Request) => r.headers.get("authorization") === `Bearer ${BENI.access_token}`;
const signIn = async () => {
  fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "beni@example.com" } });
  fireEvent.change(screen.getByLabelText("Kata sandi"), { target: { value: "rahasia-banget-1" } });
  fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
};

function setup(next: typeof TOKEN = BENI, tenants: { ani: unknown[]; next: unknown[] } = { ani: TENANT, next: TENANT }, over: Handlers = {}, path = `/demo/items?id=${R1}`) {
  const state = { changed: false, finishUpload: () => {} };
  const auths: string[] = [];
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, state.changed ? next : ANI),
    "GET /api/v1/auth/tenants": () => jsonResponse(200, state.changed ? tenants.next : tenants.ani),
    "POST /api/v1/auth/switch-tenant": () => jsonResponse(200, { access_token: jwt({ sub: "ani", tid: T2 }), token_type: "bearer", expires_in: 900 }),
    "POST /api/v1/auth/logout": () => jsonResponse(204),
    "GET /api/v1/auth/sessions": () => jsonResponse(200, []),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    "GET /api/v1/org/companies": () => page([{ id: "c1", version: 1, code: "C1", legal_name: "PT Alfa", functional_currency: "IDR", timezone: "Asia/Jakarta" }]),
    "GET /api/v1/meta/models/demo.item": () => jsonResponse(200, { ...warehouseMeta(true), key: "demo.item", endpoints: { base: "/demo/items" }, panels: [{ key: "attachments", upload: true }] }),
    "GET /api/v1/demo/items": () => page([]),
    [`GET /api/v1/demo/items/${R1}`]: () => jsonResponse(200, { id: R1, version: 1, company_id: "c1", code: "WH1", name: "Gudang Utama", branch_id: null }),
    "GET /api/v1/attachments": () => jsonResponse(200, []),
    "POST /api/v1/attachments/uploads": () => jsonResponse(201, { attachment: { id: "f1" }, upload: { url: "/store/1", method: "PUT", headers: {}, expires_at: "" } }),
    "PUT /store/1": () => new Promise<Response>((done) => { state.finishUpload = () => done(new Response(null, { status: 200 })); }),
    [CONFIRM]: () => jsonResponse(200, {}),
    [ME]: (r) => { auths.push(r.headers.get("authorization") ?? ""); return state.changed ? problem(401, "auth.unauthenticated") : jsonResponse(200, TOKEN.user); },
    ...over,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  render(<App />);
  const sent = (key: string) => f.calls.filter((c) => c.key === key).length;
  const upload = async () => {
    fireEvent.change(await screen.findByLabelText("Tambah lampiran"), { target: { files: [new File(["isi"], "a.pdf")] } });
    await waitFor(() => expect(sent("PUT /store/1")).toBe(1));
  };
  const finish = () => act(async () => { state.finishUpload(); await new Promise((r) => setTimeout(r, 10)); });
  /** Permintaan pertama Ani sesudah Beni masuk di tab lain. */
  const change = async () => {
    state.changed = true;
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.change(await screen.findByLabelText("Bahasa"), { target: { value: "en" } });
  };
  return { state, sent, upload, finish, change, auths, calls: f.calls };
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("sesi berganti pemilik", () => {
  it("langkah lanjutan yang masih berjalan tidak dikirim sebagai pengguna baru", async () => {
    const s = setup();
    await s.upload();
    await s.change();
    fireEvent.change(screen.getByLabelText("Zona waktu"), { target: { value: "Asia/Makassar" } }); // antre di belakang bahasa
    await shows(() => screen.getByText(/is now Beni Baru/));
    await s.finish();
    expect(s.sent(CONFIRM)).toBe(0);
    await shows(() => screen.getByText(/is now Beni Baru/));
    expect(s.auths).toEqual([`Bearer ${ANI.access_token}`]);
  });

  it("keluar selagi mengunggah: tidak dilanjutkan memakai sesi dari tab lain, dan tetap di halaman masuk", async () => {
    const s = setup();
    await s.upload();
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.click(await screen.findByRole("button", { name: "Keluar" }));
    await screen.findByLabelText("Email");
    s.state.changed = true;
    const refreshes = s.sent("POST /api/v1/auth/refresh");
    await s.finish();
    expect(s.sent(CONFIRM)).toBe(0);
    expect(s.sent("POST /api/v1/auth/refresh")).toBe(refreshes);
    expect(screen.getByLabelText("Email")).toBeInTheDocument();
  });

  it("pindah tenant selagi mengunggah: langkah berikutnya tidak masuk ke tenant baru", async () => {
    const s = setup(BENI, { ani: TENANTS, next: TENANT });
    await s.upload();
    fireEvent.change(screen.getByLabelText("Ganti tenant"), { target: { value: T2 } });
    await waitFor(() => expect((screen.getByLabelText("Ganti tenant") as HTMLSelectElement).value).toBe(T2));
    await s.finish();
    expect(s.sent(CONFIRM)).toBe(0);
  });

  it("pengguna baru yang harus memilih tenant tetap diberi tahu", async () => {
    const s = setup({ ...BENI, access_token: jwt({ sub: "beni" }) }, { ani: TENANT, next: TENANTS });
    await screen.findByDisplayValue("Gudang Utama");
    await s.change();
    await shows(() => screen.getByRole("button", { name: "Continue" }));
    await shows(() => screen.getByText(/is now Beni Baru/));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await shows(() => screen.getByRole("button", { name: "Dismiss" }));
  });

  it("masuk di atas sesi lain yang baru pulih: tampilan dan pekerjaan pemilik lama tidak terbawa", async () => {
    const refresh = hold();
    const login = hold();
    const s = setup(BENI, undefined, {
      "POST /api/v1/auth/refresh": refresh.answer,
      "POST /api/v1/auth/login": login.answer,
      "GET /api/v1/modules/menu": (r) => jsonResponse(200, byBeni(r) ? [] : MENU),
      [`GET /api/v1/demo/items/${R1}`]: (r) => (byBeni(r) ? problem(403, "permission.denied") : jsonResponse(200, { id: R1, version: 1, company_id: "c1", code: "WH1", name: "Gudang Utama", branch_id: null })),
    }, `/login?next=${encodeURIComponent(`/demo/items?id=${R1}`)}`);
    await signIn();
    await refresh.release(jsonResponse(200, ANI));
    await screen.findByDisplayValue("Gudang Utama");
    await s.upload();
    await login.release(jsonResponse(200, BENI));
    await waitFor(() => expect(screen.queryByDisplayValue("Gudang Utama")).toBeNull());
    await s.finish();
    expect(s.sent(CONFIRM)).toBe(0);
    expect(screen.queryByDisplayValue("Gudang Utama")).toBeNull();
    expect(s.calls.some((c) => c.key === "GET /api/v1/modules/menu" && c.auth === `Bearer ${BENI.access_token}`)).toBe(true);
  });

  it("tenant diganti di tab lain selagi daftar tenant dimuat: tab tetap selesai memuat", async () => {
    const first = hold();
    const inT2 = { ...ANI, access_token: jwt({ sub: "ani", tid: T2 }) };
    let loads = 0;
    const s = setup(inT2, undefined, { "GET /api/v1/auth/tenants": () => (++loads === 1 ? first.answer() : jsonResponse(200, TENANTS)) }, "/");
    await waitFor(() => expect(loads).toBe(1));
    s.state.changed = true;
    act(() => void window.dispatchEvent(new StorageEvent("storage", { key: "erp.tenantSignal", newValue: `${T2}:1` })));
    await waitFor(() => expect(s.sent("POST /api/v1/auth/refresh")).toBe(2));
    await first.release(jsonResponse(200, TENANTS));
    await shows(() => screen.getByLabelText("Ganti tenant"));
    expect((screen.getByLabelText("Ganti tenant") as HTMLSelectElement).value).toBe(T2);
    expect(loads).toBe(2);
  });

  it("pemulihan sesi yang gagal belakangan tidak mengeluarkan pengguna yang sudah masuk", async () => {
    const refresh = hold();
    setup(BENI, undefined, {
      "POST /api/v1/auth/refresh": () => refresh.answer().then(() => { throw new TypeError("jaringan putus"); }),
      "POST /api/v1/auth/login": () => jsonResponse(200, BENI),
    }, "/login");
    await signIn();
    await shows(() => screen.getByRole("button", { name: "Menu profil" }));
    await refresh.release(jsonResponse(200));
    expect(screen.getByRole("button", { name: "Menu profil" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
  });

  it("pindah tenant yang diminta sebelum sesi berganti tidak dijalankan untuk pengguna baru", async () => {
    let old: ((id: string) => Promise<void>) | null = null;
    let current = "";
    function Probe() {
      const { switchTenant, user } = useAuth();
      useEffect(() => {
        current = user?.full_name ?? "";
        if (current === TOKEN.user.full_name) old = switchTenant;
      });
      return null;
    }
    let changed = false;
    const f = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, changed ? BENI : ANI),
      "GET /api/v1/auth/tenants": () => jsonResponse(200, TENANTS),
      "POST /api/v1/auth/switch-tenant": () => jsonResponse(200, { access_token: jwt({ sub: "beni", tid: T2 }), token_type: "bearer", expires_in: 900 }),
    });
    vi.stubGlobal("fetch", f);
    render(<RouterProvider><I18nProvider><AuthProvider><Probe /></AuthProvider></I18nProvider></RouterProvider>);
    await waitFor(() => expect(old).not.toBeNull());
    changed = true;
    act(() => void window.dispatchEvent(new StorageEvent("storage", { key: "erp.tenantSignal", newValue: `${T2}:1` })));
    await waitFor(() => expect(current).toBe("Beni Baru"));
    await expect(old!(T2)).rejects.toThrow("session changed");
    expect(f.calls.some((c) => c.key === "POST /api/v1/auth/switch-tenant")).toBe(false);
  });
});

describe("tenant terakhir saat akun berganti di tengah permintaan (#373)", () => {
  /** Ani memilih tenant; `key` tertahan di server sampai Beni masuk lewat tab lain. */
  async function takeover(key: string, start: (auth: AuthValue) => Promise<unknown>, answer: Response) {
    let auth!: AuthValue;
    function Probe() {
      const value = useAuth();
      useEffect(() => { auth = value; });
      return null;
    }
    const held = hold();
    let changed = false;
    vi.stubGlobal("fetch", mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, { ...(changed ? BENI : ANI), access_token: jwt({ sub: changed ? "beni" : "ani" }) }),
      "GET /api/v1/auth/tenants": () => jsonResponse(200, TENANTS),
      [key]: held.answer,
    }));
    render(<RouterProvider><I18nProvider><AuthProvider><Probe /></AuthProvider></I18nProvider></RouterProvider>);
    await waitFor(() => expect(auth.tenantSelectionRequired).toBe(true));
    writeLastTenant(BENI.user.id, T1);
    const done = start(auth).then(() => "ok", (e: Error) => e.message);
    changed = true;
    act(() => void window.dispatchEvent(new StorageEvent("storage", { key: "erp.tenantSignal", newValue: `${T2}:1` })));
    await waitFor(() => expect(auth.user?.id).toBe(BENI.user.id));
    await held.release(answer);
    return { result: await done, active: auth.activeTenantId };
  }

  it("jawaban ganti tenant milik Ani yang terlambat tidak dipakai Beni", async () => {
    const late = jsonResponse(200, { access_token: jwt({ sub: "ani", tid: T2 }), token_type: "bearer", expires_in: 900 });
    const { result, active } = await takeover("POST /api/v1/auth/switch-tenant", (auth) => auth.switchTenant(T2), late);
    expect([result, active]).toEqual(["session changed", null]);
    expect([readLastTenant(TOKEN.user.id), readLastTenant(BENI.user.id)]).toEqual([null, T1]);
  });

  it("Ani keluar: hanya pilihannya sendiri yang dihapus", async () => {
    writeLastTenant(TOKEN.user.id, T2);
    await takeover("POST /api/v1/auth/logout", (auth) => auth.logout(), jsonResponse(204));
    expect([readLastTenant(TOKEN.user.id), readLastTenant(BENI.user.id)]).toEqual([null, T1]);
  });
});

describe("tampilan dan favorit di browser yang sama (#353)", () => {
  const FAVORITE = "Gudang";
  const viewButton = () => screen.queryByRole("button", { name: "Terapkan tampilan Punya Ani" });
  const favorites = () => screen.queryByRole("heading", { name: "Favorit" });
  const menuReady = () => screen.findAllByRole("button", { name: new RegExp(`${FAVORITE} (ke|dari) favorit$`) });
  /** Server saved view: daftar milik pemegang token (pengguna + tenant). */
  const viewsApi = (): Handlers => {
    const owned = new Map<string, unknown[]>();
    const of = (r: Request) => owned.get(r.headers.get("authorization")!) ?? [];
    return {
      "GET /api/v1/views": (r) => jsonResponse(200, { items: of(r) }),
      "POST /api/v1/views": async (r) => {
        const item = { ...((await r.clone().json()) as object), id: "v1", version: 1 };
        owned.set(r.headers.get("authorization")!, [...of(r), item]);
        return jsonResponse(201, item);
      },
    };
  };
  const goToList = async () => {
    fireEvent.click(screen.getAllByRole("link", { name: FAVORITE })[0]!);
    await screen.findByLabelText("Nama tampilan");
  };

  it("pengguna berikutnya tidak melihat milik pengguna sebelumnya, dan pemiliknya melihatnya lagi", async () => {
    const LEGACY = ["erp.favorites", "erp.views.demo.item", "erp.cols.demo.item"];
    localStorage.setItem(LEGACY[0]!, JSON.stringify(["demo.item"]));
    localStorage.setItem(LEGACY[1]!, JSON.stringify([{ name: "Punya Ani", search: "", filters: {}, sort: null, columns: ["code"], groupBy: null }]));
    localStorage.setItem(LEGACY[2]!, JSON.stringify(["code"]));
    const views = viewsApi();
    const s = setup(BENI, { ani: TENANT, next: TENANT }, views, "/demo/items");
    await menuReady();
    await screen.findByLabelText("Nama tampilan");
    // Peninggalan versi lama tidak jelas pemiliknya: dibuang.
    expect([favorites(), viewButton()]).toEqual([null, null]);
    expect(LEGACY.map((k) => localStorage.getItem(k))).toEqual([null, null, null]);

    fireEvent.click(screen.getByRole("button", { name: `Tambah ${FAVORITE} ke favorit` }));
    expect(favorites()).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox", { name: /Cari (?!menu)/ }), { target: { value: "PT Rahasia" } });
    fireEvent.change(screen.getByLabelText("Nama tampilan"), { target: { value: "Punya Ani" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan tampilan saat ini" }));
    await waitFor(() => expect(viewButton()).toBeInTheDocument());

    s.state.changed = true;
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.change(await screen.findByLabelText("Zona waktu"), { target: { value: "Asia/Makassar" } });
    await shows(() => screen.getByText(/Beni Baru/));
    await menuReady();
    expect(favorites()).toBeNull();
    await goToList();
    expect(viewButton()).toBeNull();
    expect(screen.queryByDisplayValue("PT Rahasia")).toBeNull();

    cleanup();
    setup(BENI, { ani: TENANT, next: TENANT }, views, "/demo/items");
    await menuReady();
    expect(favorites()).toBeInTheDocument();
    await waitFor(() => expect(viewButton()).toBeInTheDocument());
  });

  it("tampilan tersimpan tidak terbawa ke tenant lain milik pengguna yang sama, favorit terbawa", async () => {
    setup(ANI, { ani: TENANTS, next: TENANTS }, viewsApi(), "/demo/items");
    await menuReady();
    await screen.findByLabelText("Nama tampilan");
    fireEvent.click(screen.getByRole("button", { name: `Tambah ${FAVORITE} ke favorit` }));
    fireEvent.change(screen.getByRole("searchbox", { name: /Cari (?!menu)/ }), { target: { value: "PT Rahasia" } });
    fireEvent.change(screen.getByLabelText("Nama tampilan"), { target: { value: "Punya Ani" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan tampilan saat ini" }));
    await waitFor(() => expect(viewButton()).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Ganti tenant"), { target: { value: T2 } });
    await waitFor(() => expect(screen.getByLabelText("Ganti tenant")).toHaveValue(T2));
    await menuReady();
    expect(favorites()).toBeInTheDocument();
    await goToList();
    expect(viewButton()).toBeNull();
    expect(screen.queryByDisplayValue("PT Rahasia")).toBeNull();
  });
});

describe("perusahaan aktif dan halaman contoh di browser yang sama (#365)", () => {
  const C1 = "0192a000-0000-7000-8000-0000000000c1";
  const C2 = "0192a000-0000-7000-8000-0000000000c2";
  const COMPANIES = [[C1, "PT Alfa"], [C2, "PT Beta"]].map(([id, legal_name]) => ({ id, version: 1, code: legal_name, legal_name, functional_currency: "IDR", timezone: "Asia/Jakarta" }));
  const company = () => screen.getByLabelText("Perusahaan", { selector: "#company-switch" });
  const changeTimeZone = async () => {
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.change(await screen.findByLabelText("Zona waktu"), { target: { value: "Asia/Makassar" } });
  };

  it("pengguna berikutnya tidak mulai di perusahaan pilihan pengguna sebelumnya", async () => {
    const LEGACY = `erp.activeCompany.${T1}`;
    localStorage.setItem(LEGACY, C2);
    const over: Handlers = { "GET /api/v1/org/companies": () => page(COMPANIES) };
    const s = setup(BENI, undefined, over, "/");
    // Pilihan versi lama tidak jelas pemiliknya: dibuang.
    await waitFor(() => expect(company()).toHaveValue(C1));
    expect(localStorage.getItem(LEGACY)).toBeNull();
    fireEvent.change(company(), { target: { value: C2 } });
    await waitFor(() => expect(company()).toHaveValue(C2));

    s.state.changed = true;
    await changeTimeZone();
    await shows(() => screen.getByText(/Beni Baru/));
    await waitFor(() => expect(company()).toHaveValue(C1));

    cleanup();
    setup(BENI, undefined, over, "/");
    await waitFor(() => expect(company()).toHaveValue(C2));
  });

  it("pindah antara halaman contoh dan halaman biasa tidak memuat ulang shell", async () => {
    const s = setup(BENI, undefined, { "GET /api/v1/org/companies": () => page(COMPANIES) }, "/");
    await waitFor(() => expect(company()).toHaveValue(C1));
    const menus = s.sent("GET /api/v1/modules/menu");
    act(() => { window.history.pushState(null, "", "/_records"); window.dispatchEvent(new PopStateEvent("popstate")); });
    await screen.findByRole("searchbox", { name: "Cari" }, { timeout: 3000 });
    expect(company()).toHaveValue(C1);
    expect(s.sent("GET /api/v1/modules/menu")).toBe(menus);
  });

  it("pilihan sendiri tetap dipakai bila tenant baru terpilih setelah halaman contoh tampil", async () => {
    const key = activeCompanyKey({ user: TOKEN.user, activeTenantId: T1 });
    writeActiveCompany(key, C2);
    const slow = (body: unknown) => new Promise<Response>((done) => setTimeout(() => done(jsonResponse(200, body)), 25));
    setup(BENI, undefined, {
      "POST /api/v1/auth/refresh": () => slow({ ...ANI, access_token: jwt({ sub: "ani" }) }),
      "GET /api/v1/auth/tenants": () => slow(TENANT),
      "POST /api/v1/auth/switch-tenant": () => slow({ access_token: ANI.access_token, token_type: "bearer", expires_in: 900 }),
      "GET /api/v1/org/companies": () => page(COMPANIES),
    }, "/_records");
    await waitFor(() => expect(company()).toHaveValue(C2));
    expect(readActiveCompany(key)).toBe(C2);
  });

  it("isian di halaman contoh tidak tertinggal setelah sesi berakhir", async () => {
    let ended = false;
    const s = setup(BENI, undefined, {
      "POST /api/v1/auth/refresh": () => (ended ? problem(401, "auth.unauthenticated") : jsonResponse(200, ANI)),
      "GET /api/v1/org/companies": () => problem(403, "permission.denied"),
    }, "/_records");
    await screen.findByRole("button", { name: "Menu profil" });
    const search = () => screen.findByRole("searchbox", { name: "Cari" }, { timeout: 3000 }); // halaman dimuat malas
    fireEvent.change(await search(), { target: { value: "PT Rahasia" } });
    expect(await search()).toHaveValue("PT Rahasia");
    ended = s.state.changed = true;
    await changeTimeZone();
    await waitFor(() => expect(screen.getByRole("searchbox", { name: "Cari" })).toHaveValue(""));
    expect(screen.queryByRole("button", { name: "Keluar" })).toBeNull();
  });
});
