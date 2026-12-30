import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { buildLoginBody } from "./AuthProvider";
import { safeNext } from "./safeNext";
import { jsonResponse, mockApi, problem, TOKEN } from "./test-utils";
import { readLastTenant, tenantIdFromToken, writeLastTenant } from "./tenantStore";

const REFRESH = "POST /api/v1/auth/refresh";
const LOGIN = "POST /api/v1/auth/login";
const TENANTS = "GET /api/v1/auth/tenants";
const SWITCH = "POST /api/v1/auth/switch-tenant";
const T1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const T2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const LIST = [
  { tenant_id: T1, name: "PT Satu" },
  { tenant_id: T2, name: "PT Dua" },
];
const jwt = (claims: object) => `h.${btoa(JSON.stringify(claims))}.s`;
const noSession = { [REFRESH]: () => problem(401, "auth.unauthenticated") };
const type = async (label: string, value: string) => fireEvent.change(await screen.findByLabelText(label), { target: { value } });
const go = (path: string) => window.history.replaceState(null, "", path);
async function signIn() {
  await type("Email", "a@example.com");
  await type("Kata sandi", "rahasia-banget-1");
  fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
}

afterEach(() => vi.unstubAllGlobals());

beforeEach(() => {
  go("/login");
  localStorage.clear();
  sessionStorage.clear();
});

describe("tenant di login", () => {
  it("buildLoginBody menyertakan tenant_id hanya bila ada", () => {
    expect(buildLoginBody("a@b.c", "x")).toEqual({ email: "a@b.c", password: "x", client: "web" });
    expect(buildLoginBody("a@b.c", "x", T1)).toEqual({ email: "a@b.c", password: "x", client: "web", tenant_id: T1 });
  });

  it("tenantIdFromToken membaca tid dan aman untuk token rusak", () => {
    expect(tenantIdFromToken(jwt({ tid: T1 }))).toBe(T1);
    expect(tenantIdFromToken("access-1")).toBeNull();
    expect(tenantIdFromToken("a.%%%.c")).toBeNull();
  });

  it("satu tenant: dipilih otomatis lewat switch-tenant, tanpa pemilih", async () => {
    const fetchFn = mockApi({
      ...noSession,
      [LOGIN]: () => jsonResponse(200, TOKEN),
      [TENANTS]: () => jsonResponse(200, [LIST[0]]),
      [SWITCH]: () => jsonResponse(200, { access_token: "access-t1", token_type: "bearer", expires_in: 900 }),
    });
    render(<App fetchFn={fetchFn} />);
    await signIn();
    expect(await screen.findByRole("heading", { level: 1, name: /Selamat datang/ })).toBeInTheDocument();
    expect(fetchFn.calls.find((c) => c.key === SWITCH)!.body).toEqual({ tenant_id: T1 });
    expect(screen.queryByRole("heading", { name: "Pilih tenant" })).not.toBeInTheDocument();
  });

  it(">1 tenant: pemilih muncul, memilih memanggil switch-tenant, token disimpan di memori saja", async () => {
    writeLastTenant(TOKEN.user.id, T2);
    const fetchFn = mockApi({
      ...noSession,
      [LOGIN]: () => jsonResponse(200, TOKEN),
      [TENANTS]: () => jsonResponse(200, LIST),
      [SWITCH]: () => jsonResponse(200, { access_token: "access-t2", token_type: "bearer", expires_in: 900 }),
    });
    go("/login?next=%2Faccount%2Fsessions");
    render(<App fetchFn={fetchFn} />);
    await signIn();
    expect(await screen.findByRole("heading", { name: "Pilih tenant" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "PT Dua" })).toBeChecked(); // tenant terakhir dipra-pilih
    fireEvent.click(screen.getByRole("radio", { name: "PT Satu" }));
    fireEvent.click(screen.getByRole("button", { name: "Lanjut" }));
    await waitFor(() => expect(window.location.pathname).toBe("/account/sessions"));
    expect(fetchFn.calls.find((c) => c.key === SWITCH)!.body).toEqual({ tenant_id: T1 });
    expect(readLastTenant(TOKEN.user.id)).toBe(T1);
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("access-");
  });

  it("pengguna berikutnya di browser yang sama tidak mewarisi tenant terakhir pengguna sebelumnya", async () => {
    const BENI = { ...TOKEN, user: { ...TOKEN.user, id: "22222222-2222-4222-8222-222222222222", full_name: "Beni Baru" } };
    localStorage.setItem("erp.lastTenantId", T2); // versi lama, pemiliknya tidak diketahui: dibuang
    writeLastTenant(TOKEN.user.id, T2); // sesi Ani berakhir tanpa keluar
    const open = async (who: typeof TOKEN) => {
      go("/login");
      const view = render(<App fetchFn={mockApi({ ...noSession, [LOGIN]: () => jsonResponse(200, who), [TENANTS]: () => jsonResponse(200, LIST) })} />);
      await signIn();
      await screen.findByRole("heading", { name: "Pilih tenant" });
      return view;
    };
    const beni = await open(BENI);
    expect(screen.getByRole("radio", { name: "PT Satu" })).toBeChecked();
    expect(localStorage.getItem("erp.lastTenantId")).toBeNull();
    beni.unmount();
    await open(TOKEN);
    expect(screen.getByRole("radio", { name: "PT Dua" })).toBeChecked(); // pilihan Ani tetap ada untuknya
  });

  it("login -> MFA -> pemilih tenant", async () => {
    const fetchFn = mockApi({
      ...noSession,
      [LOGIN]: () => jsonResponse(200, { mfa_required: true, mfa_token: "mfa-xyz", expires_in: 300 }),
      "POST /api/v1/auth/mfa/verify": () => jsonResponse(200, TOKEN),
      [TENANTS]: () => jsonResponse(200, LIST),
    });
    render(<App fetchFn={fetchFn} />);
    await signIn();
    fireEvent.change(await screen.findByLabelText("Kode verifikasi"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verifikasi" }));
    expect(await screen.findByRole("heading", { name: "Pilih tenant" })).toBeInTheDocument();
  });

  it("halaman aplikasi tanpa tenant terpilih dialihkan ke pemilih (sesi dipulihkan)", async () => {
    go("/sales");
    const fetchFn = mockApi({ [REFRESH]: () => jsonResponse(200, TOKEN), [TENANTS]: () => jsonResponse(200, LIST) });
    render(<App fetchFn={fetchFn} />);
    expect(await screen.findByRole("heading", { name: "Pilih tenant" })).toBeInTheDocument();
    expect(window.location.search).toBe("?next=%2Fsales");
  });
});

describe("ganti tenant dari top bar", () => {
  const session = (switchHandler: () => Response | Promise<Response>) =>
    mockApi({
      [REFRESH]: () => jsonResponse(200, { ...TOKEN, access_token: jwt({ tid: T1 }) }),
      [TENANTS]: () => jsonResponse(200, LIST),
      [SWITCH]: switchHandler,
      "GET /api/v1/auth/sessions": () => jsonResponse(200, []),
    });

  it("menampilkan tenant aktif; ganti memakai token baru, mengosongkan state & kembali ke beranda", async () => {
    go("/account/sessions");
    const fetchFn = session(() => jsonResponse(200, { access_token: "access-t2", token_type: "bearer", expires_in: 900 }));
    render(<App fetchFn={fetchFn} />);
    const select = (await screen.findByLabelText("Ganti tenant")) as HTMLSelectElement;
    expect(select.value).toBe(T1);
    await screen.findByRole("heading", { name: "Sesi perangkat" });
    fireEvent.change(select, { target: { value: T2 } });
    expect(await screen.findByRole("heading", { level: 1, name: /Selamat datang/ })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
    expect(screen.queryByRole("heading", { name: "Sesi perangkat" })).not.toBeInTheDocument();
    expect((screen.getByLabelText("Ganti tenant") as HTMLSelectElement).value).toBe(T2);
    expect(fetchFn.calls.find((c) => c.key === SWITCH)!.body).toEqual({ tenant_id: T2 });
    expect(readLastTenant(TOKEN.user.id)).toBe(T2);
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("access-t2");
    // permintaan berikutnya memakai token baru
    window.history.pushState(null, "", "/account/sessions");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await screen.findByRole("heading", { name: "Sesi perangkat" });
    const last = fetchFn.calls.filter((c) => c.key === "GET /api/v1/auth/sessions").at(-1)!;
    expect(last.auth).toBe("Bearer access-t2");
  });

  it("gagal ganti: pesan netral, tenant & halaman tetap", async () => {
    go("/account/sessions");
    const fetchFn = session(() => problem(403, "tenant.access_denied"));
    render(<App fetchFn={fetchFn} />);
    const select = (await screen.findByLabelText("Ganti tenant")) as HTMLSelectElement;
    await screen.findByRole("heading", { name: "Sesi perangkat" });
    fireEvent.change(select, { target: { value: T2 } });
    expect(await screen.findByText("Anda tidak memiliki akses ke tenant ini.")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/account/sessions");
    expect((screen.getByLabelText("Ganti tenant") as HTMLSelectElement).value).toBe(T1);
    expect(readLastTenant(TOKEN.user.id)).toBeNull();
  });
});

const signal = (id: string) => act(() => void window.dispatchEvent(new StorageEvent("storage", { key: "erp.tenantSignal", newValue: `${id}:1` })));
const sessionOf = (handlers: Record<string, () => Response | Promise<Response>>) =>
  mockApi({ [TENANTS]: () => jsonResponse(200, LIST), "GET /api/v1/auth/sessions": () => jsonResponse(200, []), ...handlers });

describe("tenant berubah diam-diam & sinkron antar-tab", () => {
  beforeEach(() => vi.stubGlobal("BroadcastChannel", undefined)); // paksa jalur fallback `storage`

  it("refresh membawa tid berbeda (tab lain ganti): remount, ke beranda, notice tampil", async () => {
    go("/account/sessions");
    let tid = T1;
    const fetchFn = sessionOf({ [REFRESH]: () => jsonResponse(200, { ...TOKEN, access_token: jwt({ tid }) }) });
    render(<App fetchFn={fetchFn} />);
    const before = await screen.findByLabelText("Ganti tenant");
    await screen.findByRole("heading", { name: "Sesi perangkat" });
    tid = T2;
    signal(T2);
    expect(await screen.findByRole("heading", { level: 1, name: /Selamat datang/ })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
    expect(screen.getByText(/Tenant aktif berubah/)).toBeInTheDocument();
    const after = screen.getByLabelText("Ganti tenant") as HTMLSelectElement;
    expect(after).not.toBe(before); // seluruh shell (TopBar) ikut di-remount
    expect(after.value).toBe(T2);
  });

  it("refresh yang dimulai sebelum switch terakhir diabaikan", async () => {
    go("/account/sessions");
    let release!: () => void;
    let calls = 0;
    const fetchFn = sessionOf({
      [REFRESH]: async () => {
        calls += 1;
        if (calls === 1) return jsonResponse(200, { ...TOKEN, access_token: jwt({ tid: T1 }) });
        await new Promise<void>((r) => (release = r));
        return jsonResponse(200, { ...TOKEN, access_token: jwt({ tid: T1 }) }); // basi: tenant lama
      },
      [SWITCH]: () => jsonResponse(200, { access_token: jwt({ tid: T2 }), token_type: "bearer", expires_in: 900 }),
    });
    render(<App fetchFn={fetchFn} />);
    const select = (await screen.findByLabelText("Ganti tenant")) as HTMLSelectElement;
    signal(T2); // refresh ke-2 mulai dan menggantung
    await waitFor(() => expect(calls).toBe(2));
    fireEvent.change(select, { target: { value: T2 } });
    await waitFor(() => expect((screen.getByLabelText("Ganti tenant") as HTMLSelectElement).value).toBe(T2));
    await act(async () => release());
    expect((screen.getByLabelText("Ganti tenant") as HTMLSelectElement).value).toBe(T2);
    expect(screen.queryByText(/Tenant aktif berubah/)).not.toBeInTheDocument();
  });

  it("pengguna berganti lewat tab lain: tidak ada yang dikirim atas namanya, tenant & halaman ikut pengguna baru", async () => {
    go("/account/sessions");
    const other = { ...TOKEN, access_token: jwt({ sub: "b", tid: T2 }), user: { ...TOKEN.user, id: "22222222-2222-4222-8222-222222222222", full_name: "Beni Baru" } };
    let other_in = false;
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, other_in ? other : { ...TOKEN, access_token: jwt({ sub: "a", tid: T1 }) }),
      [TENANTS]: () => jsonResponse(200, other_in ? [LIST[1]] : LIST),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, []),
      "PATCH /api/v1/auth/me": () => (other_in ? problem(401, "auth.unauthenticated") : jsonResponse(200, TOKEN.user)),
    });
    render(<App fetchFn={fetchFn} />);
    await screen.findByLabelText("Ganti tenant");
    other_in = true;
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.change(await screen.findByLabelText("Bahasa"), { target: { value: "en" } });
    expect(await screen.findByText(/is now Beni Baru/)).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
    expect(fetchFn.calls.filter((c) => c.key === "PATCH /api/v1/auth/me")).toHaveLength(1);
    expect(screen.queryByText("PT Satu")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/is now Beni Baru/)).not.toBeInTheDocument();
  });

  it("switch berhasil menyiarkan sinyal tanpa token via BroadcastChannel", async () => {
    const posted: unknown[] = [];
    class FakeChannel {
      onmessage: unknown = null;
      postMessage(m: unknown) { posted.push(m); }
      close() {}
    }
    vi.stubGlobal("BroadcastChannel", FakeChannel);
    go("/account/sessions");
    const fetchFn = sessionOf({
      [REFRESH]: () => jsonResponse(200, { ...TOKEN, access_token: jwt({ tid: T1 }) }),
      [SWITCH]: () => jsonResponse(200, { access_token: "access-t2", token_type: "bearer", expires_in: 900 }),
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.change(await screen.findByLabelText("Ganti tenant"), { target: { value: T2 } });
    await waitFor(() => expect(posted).toEqual([{ type: "switched", tenantId: T2, from: expect.any(String) }]));
    expect(JSON.stringify(posted)).not.toContain("access-");
  });
});

describe("keamanan tambahan", () => {
  it("safeNext menolak /select-tenant", () => {
    expect(safeNext("/select-tenant")).toBe("/");
    expect(safeNext("/select-tenant?next=%2Fsales")).toBe("/");
    expect(safeNext("/sales")).toBe("/sales");
  });

  it("daftar tenant gagal dimuat: error + coba lagi (bukan shell kosong)", async () => {
    go("/");
    let ok = false;
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      [TENANTS]: () => (ok ? jsonResponse(200, [LIST[0]]) : problem(500, "internal")),
      [SWITCH]: () => jsonResponse(200, { access_token: "access-t1", token_type: "bearer", expires_in: 900 }),
    });
    render(<App fetchFn={fetchFn} />);
    expect(await screen.findByText("Daftar tenant tidak dapat dimuat. Coba lagi.")).toBeInTheDocument();
    expect(screen.queryByRole("banner")).not.toBeInTheDocument();
    ok = true;
    fireEvent.click(screen.getByRole("button", { name: "Coba lagi" }));
    expect(await screen.findByRole("heading", { level: 1, name: /Selamat datang/ })).toBeInTheDocument();
  });

  it("logout menghapus tenant terakhir dari localStorage", async () => {
    go("/");
    writeLastTenant(TOKEN.user.id, T1);
    const fetchFn = mockApi({ [REFRESH]: () => jsonResponse(200, TOKEN), "POST /api/v1/auth/logout": () => jsonResponse(204) });
    render(<App fetchFn={fetchFn} />);
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.click(await screen.findByRole("button", { name: "Keluar" }));
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
    expect(readLastTenant(TOKEN.user.id)).toBeNull();
  });
});
