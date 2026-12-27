import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { jsonResponse, mockApi, TOKEN } from "./auth/test-utils";
import { I18nProvider, useI18n } from "./i18n-context";

const SESSION = {
  id: "s1",
  current: false,
  created_at: "2026-01-01T17:30:00Z",
  last_used_at: "2026-01-01T17:30:00Z",
};

function Probe() {
  const { locale, timeZone, setLocale, setTimeZone, t } = useI18n();
  return (
    <div>
      <span data-testid="state">{`${locale}|${timeZone}`}</span>
      <span data-testid="welcome">{t("app.welcome", { name: "X" })}</span>
      <button onClick={() => setLocale("en")}>en</button>
      <button onClick={() => setTimeZone("UTC")}>utc</button>
    </div>
  );
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.lang = "";
  window.history.pushState(null, "", "/");
});

describe("preferensi bahasa & zona waktu", () => {
  it("katalog en dimuat lazy saat bahasa diganti (#232)", async () => {
    render(<I18nProvider><Probe /></I18nProvider>);
    expect(screen.getByTestId("welcome").textContent).toBe("Selamat datang di X");
    fireEvent.click(screen.getByText("en"));
    await waitFor(() => expect(screen.getByTestId("welcome").textContent).toBe("Welcome to X"));
  });

  it("bahasa tersimpan lintas remount dan mengatur <html lang>", () => {
    const first = render(<I18nProvider><Probe /></I18nProvider>);
    fireEvent.click(screen.getByText("en"));
    expect(localStorage.getItem("erp.locale")).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    first.unmount();
    render(<I18nProvider><Probe /></I18nProvider>);
    expect(screen.getByTestId("state").textContent).toMatch(/^en\|/);
  });

  it("zona waktu tersimpan; nilai tersimpan yang tidak valid kembali ke zona browser", () => {
    const browser = Intl.DateTimeFormat().resolvedOptions().timeZone;
    localStorage.setItem("erp.timeZone", "Mars/Olympus");
    const first = render(<I18nProvider><Probe /></I18nProvider>);
    expect(screen.getByTestId("state").textContent).toBe(`id|${browser}`);
    fireEvent.click(screen.getByText("utc"));
    first.unmount();
    render(<I18nProvider><Probe /></I18nProvider>);
    expect(screen.getByTestId("state").textContent).toMatch(/\|UTC$/);
  });

  it("localStorage yang melempar error tidak merusak provider", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    render(<I18nProvider><Probe /></I18nProvider>);
    fireEvent.click(screen.getByText("en"));
    expect(screen.getByTestId("state").textContent).toMatch(/^en\|/);
    vi.restoreAllMocks();
  });

  it("Accept-Language dikirim di setiap request API sesuai bahasa terpilih", async () => {
    localStorage.setItem("erp.locale", "en");
    const fetchFn = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [SESSION]),
    });
    vi.stubGlobal("fetch", fetchFn);
    window.history.pushState(null, "", "/account/sessions");
    render(<App />);
    await waitFor(() => expect(fetchFn.calls.some((c) => c.key === "GET /api/v1/auth/sessions")).toBe(true));
    expect(fetchFn.calls.length).toBeGreaterThan(1);
    expect(fetchFn.calls.every((c) => c.lang === "en")).toBe(true);
  });

  it("memilih zona waktu di TopBar mengubah jam yang ditampilkan", async () => {
    localStorage.setItem("erp.timeZone", "UTC");
    vi.stubGlobal(
      "fetch",
      mockApi({
        "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
        "GET /api/v1/auth/sessions": () => jsonResponse(200, [SESSION]),
      }),
    );
    window.history.pushState(null, "", "/account/sessions");
    render(<App />);
    await screen.findAllByText(/17\.30|17:30/);
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Zona waktu"), { target: { value: "Asia/Jakarta" } });
    });
    expect((await screen.findAllByText(/00\.30|00:30/)).length).toBeGreaterThan(0);
    expect(localStorage.getItem("erp.timeZone")).toBe("Asia/Jakarta");
  });
});

describe("preferensi tersimpan di server (PATCH /auth/me)", () => {
  const SERVER_USER = { ...TOKEN, user: { ...TOKEN.user, locale: "en", timezone: "UTC" } };

  it("nilai server non-null menimpa localStorage saat sesi dipulihkan", async () => {
    localStorage.setItem("erp.locale", "id");
    localStorage.setItem("erp.timeZone", "Asia/Jakarta");
    const fetchFn = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, SERVER_USER),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [SESSION]),
    });
    vi.stubGlobal("fetch", fetchFn);
    window.history.pushState(null, "", "/account/sessions");
    render(<App />);
    await waitFor(() => expect(localStorage.getItem("erp.locale")).toBe("en"));
    expect(localStorage.getItem("erp.timeZone")).toBe("UTC");
    expect(document.documentElement.lang).toBe("en");
    // Nilai dari server tidak boleh memicu PATCH balik.
    await new Promise((r) => setTimeout(r, 50));
    expect(fetchFn.calls.some((c) => c.key === "PATCH /api/v1/auth/me")).toBe(false);
  });

  it("nilai server null tidak menimpa pilihan lokal", async () => {
    localStorage.setItem("erp.locale", "en");
    const fetchFn = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, { ...TOKEN, user: { ...TOKEN.user, locale: null, timezone: null } }),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [SESSION]),
    });
    vi.stubGlobal("fetch", fetchFn);
    window.history.pushState(null, "", "/account/sessions");
    render(<App />);
    await waitFor(() => expect(fetchFn.calls.some((c) => c.key === "GET /api/v1/auth/sessions")).toBe(true));
    expect(localStorage.getItem("erp.locale")).toBe("en");
  });

  it("mengubah zona waktu memanggil PATCH /auth/me; gagal tetap tersimpan lokal tanpa crash", async () => {
    let fail = false;
    const fetchFn = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [SESSION]),
      "PATCH /api/v1/auth/me": () => (fail ? jsonResponse(500, { code: "boom" }, "application/problem+json") : jsonResponse(200, TOKEN.user)),
    });
    vi.stubGlobal("fetch", fetchFn);
    window.history.pushState(null, "", "/account/sessions");
    render(<App />);
    await screen.findAllByText(/17\.30|17:30/);
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Zona waktu"), { target: { value: "UTC" } });
    });
    await waitFor(() => expect(fetchFn.calls.some((c) => c.key === "PATCH /api/v1/auth/me")).toBe(true));
    expect(fetchFn.calls.find((c) => c.key === "PATCH /api/v1/auth/me")?.body).toEqual({ timezone: "UTC" });

    await new Promise((r) => setTimeout(r, 20));
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    fail = true;
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Bahasa"), { target: { value: "en" } });
    });
    await waitFor(() => expect(fetchFn.calls.filter((c) => c.key === "PATCH /api/v1/auth/me")).toHaveLength(2));
    expect(fetchFn.calls.filter((c) => c.key === "PATCH /api/v1/auth/me")[1]?.body).toEqual({ locale: "en" });
    expect(localStorage.getItem("erp.locale")).toBe("en");
    await waitFor(() => expect(warn).toHaveBeenCalled());
    warn.mockRestore();
  });

  it("perubahan beruntun diserialisasi: satu PATCH in-flight, perubahan terakhir menang", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((r) => (release = r));
    let n = 0;
    const fetchFn = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
      "GET /api/v1/auth/sessions": () => jsonResponse(200, [SESSION]),
      "PATCH /api/v1/auth/me": async () => {
        if (n++ === 0) await gate;
        return jsonResponse(200, TOKEN.user);
      },
    });
    vi.stubGlobal("fetch", fetchFn);
    window.history.pushState(null, "", "/account/sessions");
    render(<App />);
    await screen.findAllByText(/17\.30|17:30/);
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    for (const tz of ["UTC", "Asia/Makassar", "Asia/Jayapura"]) {
      await act(async () => {
        fireEvent.change(screen.getByLabelText("Zona waktu"), { target: { value: tz } });
      });
    }
    const patches = () => fetchFn.calls.filter((c) => c.key === "PATCH /api/v1/auth/me");
    await waitFor(() => expect(patches()).toHaveLength(1));
    release?.();
    await waitFor(() => expect(patches()).toHaveLength(2));
    expect(patches().map((c) => c.body)).toEqual([{ timezone: "UTC" }, { timezone: "Asia/Jayapura" }]);
    expect(localStorage.getItem("erp.timeZone")).toBe("Asia/Jayapura");
  });
});
