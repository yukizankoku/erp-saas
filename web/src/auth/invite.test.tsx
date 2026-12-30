import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { captureInviteToken, clearInviteToken, takeInviteToken } from "./inviteToken";
import { safeNext } from "./safeNext";
import { jsonResponse, mockApi, problem, TOKEN } from "./test-utils";

const API = "/api/v1/iam/invitations";
const TENANT = "22222222-2222-2222-2222-222222222222";
const REFRESH = "POST /api/v1/auth/refresh";
const LOGIN = "POST /api/v1/auth/login";
const SWITCH = "POST /api/v1/auth/switch-tenant";
const TENANTS = "GET /api/v1/auth/tenants";
const PASSWORD = "kata sandi panjang 1";
const noSession = { [REFRESH]: () => problem(401, "auth.unauthenticated") };
const offer = (has_account: boolean | null) => ({
  [`POST ${API}/lookup`]: () => jsonResponse(200, { tenant_name: "PT Alfa", invited_by_name: "Rina Pemilik", email: "a@example.com", expires_at: "2027-01-01T03:00:00Z", has_account }),
});
const joined = {
  [TENANTS]: () => jsonResponse(200, [{ tenant_id: TENANT, name: "PT Alfa", slug: "alfa" }]),
  [SWITCH]: () => jsonResponse(200, { ...TOKEN, access_token: "access-2" }),
};

function open(handlers: Parameters<typeof mockApi>[0]) {
  window.history.replaceState(null, "", "/accept-invite#token=tok-1");
  const fetchFn = mockApi({ ...noSession, ...handlers });
  const view = render(<App fetchFn={fetchFn} />);
  return { view, of: (key: string) => fetchFn.calls.filter((c) => c.key === key) };
}
const type = async (label: string, value: string) => fireEvent.change(await screen.findByLabelText(label), { target: { value } });
const press = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));

beforeEach(() => {
  clearInviteToken();
  localStorage.clear();
  sessionStorage.clear();
});

describe("token undangan", () => {
  it("dibuang dari URL sebelum render dan bertahan sampai dikosongkan", () => {
    window.history.replaceState(null, "", "/accept-invite#token=tok-sync");
    captureInviteToken();
    expect(window.location.href).not.toContain("tok-sync");
    expect(takeInviteToken()).toBe("tok-sync");
    clearInviteToken();
    expect(takeInviteToken()).toBe("");
  });

  it("halaman undangan boleh menjadi tujuan setelah masuk, halaman auth lain tidak", () => {
    expect(safeNext("/accept-invite")).toBe("/accept-invite");
    expect(safeNext("/accept-invite?x=1#token=lain")).toBe("/accept-invite");
    expect(safeNext("/reset-password")).toBe("/");
  });
});

describe("Terima undangan", () => {
  it("orang baru membuat akun lalu langsung masuk; token hanya di body", async () => {
    const f = open({ ...offer(false), [`POST ${API}/register`]: () => jsonResponse(201, { tenant_id: TENANT }), [LOGIN]: () => jsonResponse(200, TOKEN), ...joined });
    expect(await screen.findByText("PT Alfa")).toBeInTheDocument();
    expect(screen.getByText("Undangan ini untuk a@example.com.")).toBeInTheDocument();
    expect(screen.getByText("Rina Pemilik").parentElement).toHaveTextContent("Pengundang: Rina Pemilik");
    expect(screen.getByText("Jika Anda tidak mengenal pengundangnya, abaikan undangan ini.")).toBeInTheDocument();
    expect(window.location.href).not.toContain("tok-1");
    expect(await seriousViolations(f.view.container)).toEqual([]);
    await press("Buat akun dan bergabung");
    expect(await screen.findByText("Isi nama lengkap Anda.")).toBeInTheDocument();
    await type("Nama lengkap", " Sari ");
    await type("Kata sandi", PASSWORD);
    await type("Ulangi kata sandi", "berbeda");
    await press("Buat akun dan bergabung");
    expect(await screen.findByText("Kata sandi dan pengulangannya tidak sama.")).toBeInTheDocument();
    expect(f.of(`POST ${API}/register`)).toEqual([]);
    await type("Ulangi kata sandi", PASSWORD);
    await press("Buat akun dan bergabung");
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    expect(f.of(`POST ${API}/register`).at(-1)?.body).toEqual({ token: "tok-1", full_name: "Sari", password: PASSWORD });
    expect(f.of(LOGIN).at(-1)?.body).toMatchObject({ email: "a@example.com", password: PASSWORD });
    expect(takeInviteToken()).toBe("");
  });

  it("tautan yang disalin admin: tawarkan membuat akun dan masuk, tanpa menebak", async () => {
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    const f = open({ ...offer(null), [`POST ${API}/register`]: () => jsonResponse(201, { tenant_id: TENANT }), [LOGIN]: () => jsonResponse(200, TOKEN), ...joined, [TENANTS]: () => held.then(joined[TENANTS]) });
    expect(await screen.findByText(/Sudah punya akun dengan email ini/)).toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
    expect(screen.getByRole("link", { name: "Masuk untuk menerima" })).toHaveAttribute("href", "/login?next=%2Faccept-invite");
    await type("Nama lengkap", "Sari");
    await type("Kata sandi", PASSWORD);
    await type("Ulangi kata sandi", PASSWORD);
    await press("Buat akun dan bergabung");
    await waitFor(() => expect(f.of(TENANTS)).toHaveLength(1));
    expect(screen.queryByRole("button", { name: "Terima undangan" })).not.toBeInTheDocument(); // login masih berjalan
    release();
    await waitFor(() => expect(window.location.pathname).toBe("/"));
  });

  it("tautan yang disalin, sudah masuk dengan email yang diundang: langsung terima", async () => {
    open({ ...offer(null), ...joined, [REFRESH]: () => jsonResponse(200, { ...TOKEN, user: { ...TOKEN.user, email: "a@example.com" } }) });
    expect(await screen.findByRole("button", { name: "Terima undangan" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Nama lengkap")).not.toBeInTheDocument();
  });

  it("sudah bergabung tetapi gagal masuk otomatis: arahkan ke halaman masuk", async () => {
    open({ ...offer(false), [`POST ${API}/register`]: () => jsonResponse(201, { tenant_id: TENANT }), [LOGIN]: () => problem(429, "auth.too_many_attempts") });
    await type("Nama lengkap", "Sari");
    await type("Kata sandi", PASSWORD);
    await type("Ulangi kata sandi", PASSWORD);
    await press("Buat akun dan bergabung");
    expect(await screen.findByText(/Anda sudah bergabung dengan PT Alfa/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Masuk" })).toHaveAttribute("href", "/login");
  });

  it("akun yang sudah ada: masuk dulu, kembali ke undangan, lalu pindah ke tenant baru", async () => {
    let member = false;
    const f = open({
      ...offer(true),
      [LOGIN]: () => jsonResponse(200, TOKEN),
      ...joined,
      [TENANTS]: () => (member ? joined[TENANTS]!() : jsonResponse(200, [])),
      [`POST ${API}/accept`]: () => {
        member = true;
        return jsonResponse(200, { tenant_id: TENANT });
      },
    });
    fireEvent.click(await screen.findByRole("link", { name: "Masuk untuk menerima" }));
    await type("Email", "a@example.com");
    await type("Kata sandi", PASSWORD);
    await press("Masuk");
    expect(await screen.findByText("Anda masuk sebagai a@example.com.")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/accept-invite");
    await press("Terima undangan");
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    expect(f.of(`POST ${API}/accept`).at(-1)).toMatchObject({ body: { token: "tok-1" }, auth: "Bearer access-1" });
    expect(f.of(SWITCH).at(-1)?.body).toEqual({ tenant_id: TENANT });
  });

  it("masuk dengan akun lain: minta keluar dulu, lalu kembali ke undangan", async () => {
    const f = open({
      ...offer(true),
      [REFRESH]: () => jsonResponse(200, { ...TOKEN, user: { ...TOKEN.user, email: "lain@example.com" } }),
      "POST /api/v1/auth/logout": () => jsonResponse(204),
    });
    expect(await screen.findByText(/Anda sedang masuk sebagai lain@example.com/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Terima undangan" })).not.toBeInTheDocument();
    await press("Keluar");
    expect(await screen.findByRole("link", { name: "Masuk untuk menerima" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/accept-invite");
    expect(f.of(`POST ${API}/lookup`).at(-1)?.body).toEqual({ token: "tok-1" });
  });

  it("tautan lain di tab yang sama menggantikan undangan lama", async () => {
    const f = open({ [`POST ${API}/lookup`]: () => problem(400, "iam.invitation_invalid") });
    expect(await screen.findByText(/Tautan undangan salah, sudah dipakai/)).toBeInTheDocument();
    window.location.hash = "#token=tok-2";
    await waitFor(() => expect(f.of(`POST ${API}/lookup`).at(-1)?.body).toEqual({ token: "tok-2" }));
    expect(window.location.href).not.toContain("tok-2");
  });

  it("akun ternyata sudah dibuat sejak halaman dibuka: beralih ke jalur masuk", async () => {
    open({ ...offer(null), [`POST ${API}/register`]: () => problem(409, "iam.invitation_account_exists") });
    await type("Nama lengkap", "Sari");
    await type("Kata sandi", PASSWORD);
    await type("Ulangi kata sandi", PASSWORD);
    await press("Buat akun dan bergabung");
    expect(await screen.findByText("Email ini sudah punya akun. Masuk dulu untuk menerima undangan.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Masuk untuk menerima" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Nama lengkap")).not.toBeInTheDocument();
  });

  it("paket tenant pengundang tidak aktif: pesan untuk penerima, tanpa banner di tenant sendiri", async () => {
    open({
      ...offer(true),
      [REFRESH]: () => jsonResponse(200, { ...TOKEN, user: { ...TOKEN.user, email: "a@example.com" } }),
      ...joined,
      [`POST ${API}/accept`]: () => problem(403, "plan.read_only"),
    });
    await press("Terima undangan");
    expect(await screen.findByText(/Paket tenant ini sedang tidak aktif/)).toBeInTheDocument();
  });

  it("undangan tidak berlaku atau tautan tanpa token: pesan jelas; galat lain bisa dicoba lagi", async () => {
    let lookup = () => problem(500, "internal");
    const first = open({ [`POST ${API}/lookup`]: () => lookup() });
    const retry = await screen.findByRole("button", { name: "Coba lagi" });
    lookup = () => problem(400, "iam.invitation_invalid");
    fireEvent.click(retry);
    expect(await screen.findByText(/Tautan undangan salah, sudah dipakai/)).toBeInTheDocument();
    first.view.unmount();
    clearInviteToken();
    window.history.replaceState(null, "", "/accept-invite");
    render(<App fetchFn={mockApi(noSession)} />);
    expect(await screen.findByText(/Tautan undangan salah, sudah dipakai/)).toBeInTheDocument();
  });
});
