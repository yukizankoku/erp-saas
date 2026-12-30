import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { App } from "../App";
import { seriousViolations } from "../axe";
import { safeNext } from "./safeNext";
import { captureSignupToken, clearSignupToken, takeSignupToken } from "./signupToken";
import { jsonResponse, mockApi, problem, TOKEN } from "./test-utils";

const API = "/api/v1/iam/signup";
const TENANT = "22222222-2222-2222-2222-222222222222";
const REFRESH = "POST /api/v1/auth/refresh";
const LOGIN = "POST /api/v1/auth/login";
const PASSWORD = "kata sandi panjang 1";
const isOpen = (open: boolean) => ({ [`GET ${API}`]: () => jsonResponse(200, { open }) });
const offered = (existing_account: boolean) => ({ [`POST ${API}/lookup`]: () => jsonResponse(200, { email: "a@example.com", expires_at: "2027-01-01T03:00:00Z", existing_account }) });
const offer = offered(false);
const signedIn = {
  [LOGIN]: () => jsonResponse(200, TOKEN),
  "GET /api/v1/auth/tenants": () => jsonResponse(200, [{ tenant_id: TENANT, name: "PT Alfa" }]),
  "POST /api/v1/auth/switch-tenant": () => jsonResponse(200, { ...TOKEN, access_token: "access-2" }),
};

function open(path: string, handlers: Parameters<typeof mockApi>[0]) {
  window.history.replaceState(null, "", path);
  const fetchFn = mockApi({ [REFRESH]: () => problem(401, "auth.unauthenticated"), ...handlers });
  const view = render(<App fetchFn={fetchFn} />);
  return { view, of: (key: string) => fetchFn.calls.filter((c) => c.key === key) };
}
const type = async (label: string, value: string) => fireEvent.change(await screen.findByLabelText(label), { target: { value } });
const press = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
async function fill() {
  await type("Nama lengkap", " Sari ");
  await type("Nama perusahaan", " PT Alfa ");
  await type("Kata sandi", PASSWORD);
  await type("Ulangi kata sandi", PASSWORD);
}

beforeEach(() => {
  clearSignupToken();
  localStorage.clear();
  sessionStorage.clear();
});

describe("Daftar: minta tautan", () => {
  it("halaman masuk menawarkan pendaftaran hanya selama dibuka", async () => {
    const shut = open("/login", isOpen(false));
    await waitFor(() => expect(shut.of(`GET ${API}`)).toHaveLength(1));
    expect(await screen.findByRole("link", { name: "Lupa kata sandi?" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Daftar" })).not.toBeInTheDocument();
    shut.view.unmount();
    open("/login", isOpen(true));
    expect(await screen.findByRole("link", { name: "Daftar" })).toHaveAttribute("href", "/signup");
  });

  it("satu pesan sukses untuk semua email", async () => {
    const f = open("/signup", { ...isOpen(true), [`POST ${API}`]: () => new Response(null, { status: 202 }) });
    await type("Email", " a@example.com ");
    expect(await seriousViolations(f.view.container)).toEqual([]);
    await press("Kirim tautan");
    expect(await screen.findByText(/Periksa kotak masuk Anda/)).toBeInTheDocument();
    expect(f.of(`POST ${API}`).at(-1)?.body).toEqual({ email: "a@example.com" });
  });

  it("tertutup: tanpa formulir", async () => {
    open("/signup", isOpen(false));
    expect(await screen.findByText("Pendaftaran mandiri sedang ditutup.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Email")).not.toBeInTheDocument();
  });
});

describe("Daftar: isi data dari tautan", () => {
  it("token dibuang dari URL dan halaman ini tidak pernah menjadi tujuan setelah masuk", () => {
    window.history.replaceState(null, "", "/signup#token=tok-sync");
    captureSignupToken();
    expect(window.location.href).not.toContain("tok-sync");
    expect(takeSignupToken()).toBe("tok-sync");
    expect(safeNext("/signup")).toBe("/");
  });

  it("membuat akun, masuk, lalu membuka halaman Perusahaan", async () => {
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    const slow = { "GET /api/v1/auth/tenants": () => held.then(signedIn["GET /api/v1/auth/tenants"]) };
    const f = open("/signup#token=tok-1", { ...offer, ...signedIn, ...slow, [`POST ${API}/complete`]: () => jsonResponse(201, { tenant_id: TENANT }) });
    await type("Nama lengkap", "Sari");
    expect(screen.getByText(/Akun ini dibuat untuk a@example.com/)).toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
    await press("Buat akun");
    expect(await screen.findByText("Isi nama perusahaan Anda.")).toBeInTheDocument();
    await fill();
    await type("Ulangi kata sandi", "berbeda");
    await press("Buat akun");
    expect(await screen.findByText("Kata sandi dan pengulangannya tidak sama.")).toBeInTheDocument();
    expect(f.of(`POST ${API}/complete`)).toEqual([]);
    await type("Ulangi kata sandi", PASSWORD);
    await type("Bidang usaha", "services");
    await press("Buat akun");
    await waitFor(() => expect(f.of("GET /api/v1/auth/tenants")).toHaveLength(1));
    expect(screen.queryByRole("button", { name: "Keluar" })).not.toBeInTheDocument(); // login masih berjalan
    release();
    await waitFor(() => expect(window.location.pathname).toBe("/org/companies"));
    expect(f.of(`POST ${API}/complete`).at(-1)?.body).toEqual({ token: "tok-1", full_name: "Sari", company_name: "PT Alfa", password: PASSWORD, industry: "services" });
    expect(f.of(LOGIN).at(-1)?.body).toMatchObject({ email: "a@example.com", password: PASSWORD, tenant_id: TENANT });
    expect(takeSignupToken()).toBe("");
  });

  it("akun yang belum terbukti: sebut akibatnya dan tawarkan masuk saja", async () => {
    const f = open("/signup#token=tok-1", offered(true));
    expect(await screen.findByText(/kata sandi baru menggantikan yang lama/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Masuk dengan akun itu" })).toHaveAttribute("href", "/login");
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("akun sudah dibuat tetapi gagal masuk otomatis: arahkan ke halaman masuk", async () => {
    open("/signup#token=tok-1", { ...offer, [`POST ${API}/complete`]: () => jsonResponse(201, { tenant_id: TENANT }), [LOGIN]: () => problem(429, "auth.too_many_attempts") });
    await fill();
    await press("Buat akun");
    expect(await screen.findByText(/Akun Anda sudah dibuat/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Masuk" })).toHaveAttribute("href", "/login");
  });

  it("tautan tidak berlaku: tawarkan tautan baru", async () => {
    open("/signup#token=tok-1", { ...isOpen(true), [`POST ${API}/lookup`]: () => problem(400, "iam.signup_invalid") });
    expect(await screen.findByRole("alert")).toHaveTextContent("Tautan pendaftaran salah, sudah dipakai, atau kedaluwarsa.");
    await press("Minta tautan baru");
    expect(await screen.findByLabelText("Email")).toBeInTheDocument();
  });

  it("email keburu punya akun saat dikirim: arahkan masuk, tanpa coba lagi", async () => {
    open("/signup#token=tok-1", { ...offer, [`POST ${API}/complete`]: () => problem(409, "iam.signup_account_exists") });
    await fill();
    await press("Buat akun");
    expect(await screen.findByText("Email ini sudah punya akun. Masuk dengan akun itu.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(takeSignupToken()).toBe(""); // kembali ke /signup = minta tautan untuk email lain
    expect(screen.getByRole("link", { name: "Kembali ke halaman masuk" })).toBeInTheDocument();
  });

  it("galat jaringan bisa dicoba lagi; isian tetap ada saat pengiriman gagal", async () => {
    let up = false;
    open("/signup#token=tok-1", { [`POST ${API}/lookup`]: () => (up ? offer[`POST ${API}/lookup`]!() : problem(500, "internal")), [`POST ${API}/complete`]: () => problem(429, "auth.too_many_attempts") });
    await screen.findByRole("button", { name: "Coba lagi" });
    up = true;
    await press("Coba lagi");
    await fill();
    await press("Buat akun");
    await waitFor(() => expect(screen.getByRole("alert")).not.toBeEmptyDOMElement());
    expect(screen.getByLabelText("Nama perusahaan")).toHaveValue(" PT Alfa ");
  });

  it("sedang masuk dengan akun lain: minta keluar dulu, lalu kembali ke tautan yang sama", async () => {
    const f = open("/signup#token=tok-1", { ...offer, [REFRESH]: () => jsonResponse(200, { ...TOKEN, user: { ...TOKEN.user, email: "lain@example.com" } }), "POST /api/v1/auth/logout": () => jsonResponse(204) });
    expect(await screen.findByText(/Anda sedang masuk sebagai lain@example.com/)).toBeInTheDocument();
    await press("Keluar");
    expect(await screen.findByLabelText("Nama perusahaan")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/signup");
    expect(f.of(`POST ${API}/lookup`).at(-1)?.body).toEqual({ token: "tok-1" });
  });
});
