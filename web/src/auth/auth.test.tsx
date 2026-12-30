import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { App } from "../App";
import { draftKey, writeDraft } from "../records/drafts";
import { captureResetToken, clearResetToken, takeResetToken } from "./resetToken";
import { safeNext } from "./safeNext";
import { jsonResponse, mockApi, problem, TOKEN } from "./test-utils";

const REFRESH = "POST /api/v1/auth/refresh";
const LOGIN = "POST /api/v1/auth/login";
const noSession = { [REFRESH]: () => problem(401, "auth.unauthenticated") };

const type = async (label: string, value: string) => fireEvent.change(await screen.findByLabelText(label), { target: { value } });
const go = (path: string) => window.history.replaceState(null, "", path);

beforeEach(() => {
  go("/");
  localStorage.clear();
  sessionStorage.clear();
});

describe("login", () => {
  it("berhasil: masuk ke halaman tujuan, token tidak disimpan di storage", async () => {
    go("/login");
    const fetchFn = mockApi({ ...noSession, [LOGIN]: () => jsonResponse(200, TOKEN) });
    render(<App fetchFn={fetchFn} />);
    await type("Email", "a@example.com");
    await type("Kata sandi", "rahasia-banget-1");
    fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
    expect(await screen.findByRole("heading", { level: 1, name: /Selamat datang/ })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
    const login = fetchFn.calls.find((c) => c.key === LOGIN)!;
    expect(login.body).toEqual({ email: "a@example.com", password: "rahasia-banget-1", client: "web" });
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain("access-1");
  });

  it("kredensial salah menampilkan pesan error terjemahan", async () => {
    go("/login");
    const fetchFn = mockApi({ ...noSession, [LOGIN]: () => problem(401, "auth.invalid_credentials") });
    render(<App fetchFn={fetchFn} />);
    await type("Email", "a@example.com");
    await type("Kata sandi", "salah");
    fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Email atau kata sandi salah.");
  });

  it("login -> MFA -> berhasil", async () => {
    go("/login?next=%2Faccount%2Fsessions");
    const fetchFn = mockApi({
      ...noSession,
      [LOGIN]: () => jsonResponse(200, { mfa_required: true, mfa_token: "mfa-xyz", expires_in: 300 }),
      "POST /api/v1/auth/mfa/verify": () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, []),
    });
    render(<App fetchFn={fetchFn} />);
    await type("Email", "a@example.com");
    await type("Kata sandi", "rahasia-banget-1");
    fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
    const code = await screen.findByLabelText("Kode verifikasi");
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verifikasi" }));
    expect(await screen.findByRole("heading", { name: "Sesi perangkat" })).toBeInTheDocument();
    expect(fetchFn.calls.find((c) => c.key.endsWith("/mfa/verify"))!.body).toEqual({ mfa_token: "mfa-xyz", code: "123456" });
    expect(window.location.pathname).toBe("/account/sessions");
  });

  it("MFA dengan kode pemulihan mengirim recovery_code", async () => {
    go("/login");
    const fetchFn = mockApi({
      ...noSession,
      [LOGIN]: () => jsonResponse(200, { mfa_required: true, mfa_token: "mfa-xyz", expires_in: 300 }),
      "POST /api/v1/auth/mfa/verify": () => jsonResponse(200, TOKEN),
    });
    render(<App fetchFn={fetchFn} />);
    await type("Email", "a@example.com");
    await type("Kata sandi", "x");
    fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
    fireEvent.click(await screen.findByRole("button", { name: "Pakai kode pemulihan" }));
    await type("Kode pemulihan", "abcd-efgh");
    fireEvent.click(screen.getByRole("button", { name: "Verifikasi" }));
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    expect(fetchFn.calls.find((c) => c.key.endsWith("/mfa/verify"))!.body).toEqual({ mfa_token: "mfa-xyz", recovery_code: "abcd-efgh" });
  });

  it("halaman MFA tanpa tantangan kembali ke login", async () => {
    go("/mfa");
    render(<App fetchFn={mockApi(noSession)} />);
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
  });

  it("next berbahaya diabaikan setelah login", async () => {
    go("/login?next=%2F%2Fevil.example.com");
    const fetchFn = mockApi({ ...noSession, [LOGIN]: () => jsonResponse(200, TOKEN) });
    render(<App fetchFn={fetchFn} />);
    await type("Email", "a@example.com");
    await type("Kata sandi", "x");
    fireEvent.click(screen.getByRole("button", { name: "Masuk" }));
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    expect(window.location.hostname).not.toBe("evil.example.com");
  });
});

describe("sesi", () => {
  it("tanpa sesi, halaman aplikasi mengarah ke login dengan next", async () => {
    go("/sales/orders");
    render(<App fetchFn={mockApi(noSession)} />);
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
    expect(new URLSearchParams(window.location.search).get("next")).toBe("/sales/orders");
  });

  it("refresh gagal saat request 401 → token dibuang dan redirect ke login", async () => {
    go("/account/sessions");
    let refreshes = 0;
    const fetchFn = mockApi({
      [REFRESH]: () => (refreshes++ === 0 ? jsonResponse(200, TOKEN) : problem(401, "auth.unauthenticated")),
      "GET /api/v1/auth/sessions": () => problem(401, "auth.unauthenticated"),
    });
    render(<App fetchFn={fetchFn} />);
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
    expect(new URLSearchParams(window.location.search).get("next")).toBe("/account/sessions");
    expect(refreshes).toBe(2);
  });
});

describe("captureResetToken", () => {
  it("membuang token dari URL secara sinkron sebelum render", () => {
    window.history.replaceState(null, "", "/reset-password?token=tok-sync&x=1");
    captureResetToken();
    expect(window.location.href).not.toContain("tok-sync");
    expect(window.location.search).toBe("?x=1");
    expect(takeResetToken()).toBe("tok-sync");
    clearResetToken();
    expect(takeResetToken()).toBe("");
  });
});

describe("safeNext (open redirect)", () => {
  it.each([
    ["https://evil.example.com/x", "/"],
    ["//evil.example.com", "/"],
    ["/\\evil.example.com", "/"],
    ["javascript:alert(1)", "/"],
    ["/ok\n//evil", "/"],
    ["", "/"],
    [null, "/"],
    ["/login", "/"],
    ["/.//evil.example.com", "/"],
    ["/..//evil.example.com", "/"],
    ["/%2e//evil.example.com", "/"],
    ["/a/..//evil.example.com", "/"],
    ["/sales/orders?x=1#h", "/sales/orders?x=1#h"],
  ])("%s -> %s", (input, expected) => {
    expect(safeNext(input)).toBe(expected);
  });
});

describe("lupa & reset password", () => {
  it("menampilkan pesan netral yang sama dan tidak menyebut akun", async () => {
    go("/forgot-password");
    const fetchFn = mockApi({ ...noSession, "POST /api/v1/auth/password-reset/request": () => jsonResponse(202) });
    render(<App fetchFn={fetchFn} />);
    await type("Email", "tidak-ada@example.com");
    fireEvent.click(screen.getByRole("button", { name: "Kirim tautan" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Jika email tersebut terdaftar");
    expect(fetchFn.calls.find((c) => c.key.includes("password-reset"))!.body).toEqual({ email: "tidak-ada@example.com" });
  });

  it("token reset dibuang dari URL dan dikirim sekali", async () => {
    go("/reset-password?token=tok-123");
    const fetchFn = mockApi({ ...noSession, "POST /api/v1/auth/password-reset/confirm": () => jsonResponse(204) });
    render(<App fetchFn={fetchFn} />);
    const field = await screen.findByLabelText("Kata sandi baru");
    expect(field).toHaveAttribute("autocomplete", "new-password");
    await waitFor(() => expect(window.location.search).toBe(""));
    expect(window.location.href).not.toContain("tok-123");
    await type("Kata sandi baru", "kata-sandi-panjang-1");
    await type("Ulangi kata sandi baru", "kata-sandi-panjang-1");
    fireEvent.click(screen.getByRole("button", { name: "Simpan kata sandi" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Kata sandi berhasil diubah");
    expect(fetchFn.calls.find((c) => c.key.includes("confirm"))!.body).toEqual({ token: "tok-123", new_password: "kata-sandi-panjang-1" });
  });

  it("kata sandi tidak sama ditolak di klien", async () => {
    go("/reset-password?token=tok-123");
    render(<App fetchFn={mockApi(noSession)} />);
    await type("Kata sandi baru", "kata-sandi-panjang-1");
    await type("Ulangi kata sandi baru", "kata-sandi-panjang-2");
    fireEvent.click(screen.getByRole("button", { name: "Simpan kata sandi" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("tidak sama");
  });
});

describe("sesi perangkat", () => {
  const sess = (id: string, current: boolean, ua: string) => ({
    id, current, user_agent: ua, ip_address: "10.0.0.1",
    created_at: "2026-01-01T00:00:00Z", last_used_at: "2026-01-02T00:00:00Z", expires_at: "2026-02-01T00:00:00Z",
  });
  const A = "aaaaaaaa-0000-0000-0000-000000000001";
  const B = "bbbbbbbb-0000-0000-0000-000000000002";

  it("menandai sesi saat ini dan mencabut sesi lain lalu memuat ulang daftar", async () => {
    go("/account/sessions");
    let list = [sess(A, true, "Firefox"), sess(B, false, "Chrome")];
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, list),
      [`DELETE /api/v1/auth/sessions/${B}`]: () => {
        list = [list[0]!];
        return jsonResponse(204);
      },
    });
    render(<App fetchFn={fetchFn} />);
    expect(await screen.findByText("Perangkat ini")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cabut sesi Chrome" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ya, lanjutkan" }));
    await waitFor(() => expect(screen.queryByText("Chrome")).not.toBeInTheDocument());
    expect(fetchFn.calls.some((c) => c.key === `DELETE /api/v1/auth/sessions/${B}` && c.auth === "Bearer access-1")).toBe(true);
  });

  it("mencabut semua sesi lain: konfirmasi, satu POST, notice jumlah, daftar dimuat ulang", async () => {
    go("/account/sessions");
    let list = [sess(A, true, "Firefox"), sess(B, false, "Chrome")];
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, list),
      "POST /api/v1/auth/sessions/revoke-others": () => {
        list = [list[0]!];
        return jsonResponse(200, { revoked: 1 });
      },
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.click(await screen.findByRole("button", { name: "Cabut semua sesi lain" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Cabut semua sesi lain?");
    const ok = screen.getByRole("button", { name: "Ya, lanjutkan" });
    act(() => { // satu batch: klik kedua terjadi sebelum dialog tertutup
      ok.click();
      ok.click();
    });
    expect(await screen.findByText("1 sesi lain dicabut.")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("Chrome")).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Cabut semua sesi lain" })).not.toBeInTheDocument();
    expect(fetchFn.calls.filter((c) => c.key === "POST /api/v1/auth/sessions/revoke-others")).toHaveLength(1);
  });

  it("cabut semua sesi lain gagal: galat tampil, daftar tetap", async () => {
    go("/account/sessions");
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [sess(A, true, "Firefox"), sess(B, false, "Chrome")]),
      "POST /api/v1/auth/sessions/revoke-others": () => problem(500, "internal"),
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.click(await screen.findByRole("button", { name: "Cabut semua sesi lain" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ya, lanjutkan" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("Chrome")).toBeInTheDocument();
    expect(screen.queryByText(/sesi lain dicabut/)).not.toBeInTheDocument();
  });

  it("pencabutan berhasil tapi muat ulang gagal: daftar diperbarui lokal, tanpa galat (#189)", async () => {
    go("/account/sessions");
    let calls = 0;
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => {
        calls += 1;
        return calls === 1
          ? jsonResponse(200, [sess(A, true, "Firefox"), sess(B, false, "Chrome")])
          : problem(500, "internal");
      },
      "POST /api/v1/auth/sessions/revoke-others": () => jsonResponse(200, { revoked: 1 }),
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.click(await screen.findByRole("button", { name: "Cabut semua sesi lain" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ya, lanjutkan" }));
    expect(await screen.findByText("1 sesi lain dicabut.")).toBeInTheDocument();
    await waitFor(() => expect(calls).toBe(2));
    expect(screen.queryByText("Chrome")).not.toBeInTheDocument();
    expect(screen.getByText("Firefox")).toBeInTheDocument();
    for (const alert of screen.queryAllByRole("alert")) expect(alert).toBeEmptyDOMElement();
  });

  it("tanpa sesi lain tidak ada tombol cabut semua", async () => {
    go("/account/sessions");
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [sess(A, true, "Firefox")]),
    });
    render(<App fetchFn={fetchFn} />);
    expect(await screen.findByText("Perangkat ini")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cabut semua sesi lain" })).not.toBeInTheDocument();
  });

  it("mencabut sesi saat ini = logout", async () => {
    go("/account/sessions");
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [sess(A, true, "Firefox")]),
      "POST /api/v1/auth/logout": () => jsonResponse(204),
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.click(await screen.findByRole("button", { name: "Keluar dari perangkat ini" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ya, lanjutkan" }));
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
    expect(window.location.search).toBe("");
    expect(fetchFn.calls.some((c) => c.key === "POST /api/v1/auth/logout")).toBe(true);
  });

  it("batal pada dialog konfirmasi tidak memanggil API", async () => {
    go("/account/sessions");
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [sess(A, true, "Firefox"), sess(B, false, "Chrome")]),
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.click(await screen.findByRole("button", { name: "Cabut sesi Chrome" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Cabut sesi ini?");
    fireEvent.click(screen.getByRole("button", { name: "Batal" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(fetchFn.calls.some((c) => c.key.startsWith("DELETE"))).toBe(false);
    expect(screen.getByText("Chrome")).toBeInTheDocument();
  });
});

describe("pemberitahuan sesi berakhir", () => {
  const A = "aaaaaaaa-0000-0000-0000-000000000001";
  const sess = (id: string, current: boolean, ua: string) => ({
    id, current, user_agent: ua, ip_address: "10.0.0.1",
    created_at: "2026-01-01T00:00:00Z", last_used_at: "2026-01-02T00:00:00Z", expires_at: "2026-02-01T00:00:00Z",
  });
  /** Isian form yang belum disimpan (ADR 0019 §5). */
  const DRAFT = draftKey({ userId: TOKEN.user.id, tenantId: "t", companyId: "c", model: "demo.item" });
  const leaveDraft = () => writeDraft(DRAFT, { values: { name: "Baru" } });

  it("kunjungan baru ke /login tidak menampilkan pemberitahuan", async () => {
    go("/login");
    render(<App fetchFn={mockApi(noSession)} />);
    await screen.findByLabelText("Email");
    expect(screen.queryByText("Sesi Anda telah berakhir, silakan masuk kembali.")).not.toBeInTheDocument();
  });

  it("refresh gagal saat sesi aktif -> /login menampilkan pemberitahuan, next tetap aman, isian form tetap ada", async () => {
    leaveDraft();
    go("/account/sessions");
    let refreshes = 0;
    const fetchFn = mockApi({
      [REFRESH]: () => (refreshes++ === 0 ? jsonResponse(200, TOKEN) : problem(401, "auth.unauthenticated")),
      "GET /api/v1/auth/sessions": () => problem(401, "auth.unauthenticated"),
    });
    render(<App fetchFn={fetchFn} />);
    expect(await screen.findByText("Sesi Anda telah berakhir, silakan masuk kembali.")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/login");
    expect(new URLSearchParams(window.location.search).get("next")).toBe("/account/sessions");
    expect(window.location.search).not.toContain("expired");
    expect(sessionStorage.getItem(DRAFT)).not.toBeNull();
  });

  it("logout eksplisit tidak menampilkan pemberitahuan dan membuang isian form", async () => {
    leaveDraft();
    go("/account/sessions");
    const fetchFn = mockApi({
      [REFRESH]: () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [sess(A, true, "Firefox")]),
      "POST /api/v1/auth/logout": () => jsonResponse(204),
    });
    render(<App fetchFn={fetchFn} />);
    fireEvent.click(await screen.findByRole("button", { name: "Keluar dari perangkat ini" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ya, lanjutkan" }));
    expect(sessionStorage.getItem(DRAFT)).toBeNull(); // tanpa menunggu jawaban server
    leaveDraft(); // diketik selagi menunggu
    await screen.findByLabelText("Email");
    expect(sessionStorage.getItem(DRAFT)).toBeNull();
    expect(screen.queryByText("Sesi Anda telah berakhir, silakan masuk kembali.")).not.toBeInTheDocument();
  });
});
