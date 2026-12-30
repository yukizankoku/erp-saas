import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { safeLink } from "./api";

const N1 = { id: "n1", event_type: "approval.requested", title: "Persetujuan baru", body: "<b>PO-1</b>", payload: {}, link: "/purchasing/orders", read_at: null, created_at: "2026-12-01T03:00:00Z" };
const N2 = { id: "n2", event_type: "x", title: "Jahat", body: "b", payload: {}, link: "javascript:alert(1)", read_at: null, created_at: "2026-12-01T03:00:00Z" };

function setup(extra: Record<string, (r: Request) => Response> = {}) {
  let unread = 2;
  const fetchMock = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/notifications/unread-count": () => jsonResponse(200, { count: unread }),
    "GET /api/v1/notifications": () => jsonResponse(200, { items: [N1, N2], next_cursor: null }),
    "POST /api/v1/notifications/n1/read": () => {
      unread -= 1;
      return jsonResponse(200, { ...N1, read_at: "2026-12-02T00:00:00Z" });
    },
    "POST /api/v1/notifications/read-all": () => {
      unread = 0;
      return jsonResponse(200, { updated: 2 });
    },
    "GET /api/v1/notifications/preferences": () => jsonResponse(200, { items: [{ event_type: "approval.requested", title: "Persetujuan", in_app: true, email: true }], email_verified: true }),
    "GET /api/v1/notifications/quiet-hours": () => jsonResponse(200, { start: null, end: null, timezone: "Asia/Jakarta" }),
    "PUT /api/v1/notifications/preferences": () => jsonResponse(200, { items: [{ event_type: "approval.requested", title: "Persetujuan", in_app: true, email: false }] }),
    "PUT /api/v1/notifications/quiet-hours": () => jsonResponse(200, { start: "22:00:00", end: "06:00:00", timezone: "Asia/Jakarta" }),
    ...extra,
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const count = (f: ReturnType<typeof setup>, key: string) => f.calls.filter((c) => c.key === key).length;

beforeEach(() => {
  localStorage.clear();
  window.history.pushState(null, "", "/");
});
afterEach(() => vi.useRealTimers());

describe("safeLink", () => {
  it("hanya menerima path internal relatif", () => {
    expect(safeLink("/sales/orders?x=1")).toBe("/sales/orders?x=1");
    for (const bad of ["https://evil.test/x", "//evil.test", "javascript:alert(1)", "/\\evil", "/.//evil.test", "", null]) {
      expect(safeLink(bad as string | null)).toBeNull();
    }
  });
});

describe("lonceng notifikasi", () => {
  it("menampilkan badge, menandai dibaca satu/semua, teks tidak dirender sebagai HTML", async () => {
    const f = setup();
    const { container } = render(<App />);
    const bell = await screen.findByRole("button", { name: "Notifikasi, 2 belum dibaca" });
    fireEvent.click(bell);
    const panel = await screen.findByRole("group", { name: /Notifikasi/ });
    expect(await within(panel).findByText("<b>PO-1</b>")).toBeInTheDocument();
    expect(container.querySelector("b")).toBeNull();
    expect(within(panel).queryByRole("link", { name: "Jahat" })).toBeNull(); // javascript: ditolak
    expect(within(panel).getByRole("link", { name: "Persetujuan baru" })).toHaveAttribute("href", "/purchasing/orders");

    fireEvent.click(within(panel).getByRole("button", { name: "Tandai dibaca: Persetujuan baru" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Notifikasi, 1 belum dibaca" })).toBeInTheDocument());
    expect(count(f, "POST /api/v1/notifications/n1/read")).toBe(1);

    fireEvent.click(within(panel).getByRole("button", { name: "Tandai semua dibaca" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Notifikasi" })).toBeInTheDocument());
    expect(count(f, "POST /api/v1/notifications/read-all")).toBe(1);
  });

  it("tanpa pelanggaran axe critical/serious (dropdown terbuka)", async () => {
    setup();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Notifikasi, 2 belum dibaca" }));
    await screen.findByText("Persetujuan baru");
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("berhenti polling dan menyembunyikan lonceng setelah 404", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const f = setup({ "GET /api/v1/notifications/unread-count": () => problem(404, "not_found") });
    render(<App />);
    await waitFor(() => expect(count(f, "GET /api/v1/notifications/unread-count")).toBe(1));
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Notifikasi/ })).toBeNull());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(180_000);
    });
    expect(count(f, "GET /api/v1/notifications/unread-count")).toBe(1);
  });

  it("polling tiap 60 dtk dan jeda saat tab tersembunyi", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const f = setup();
    render(<App />);
    await screen.findByRole("button", { name: "Notifikasi, 2 belum dibaca" });
    const key = "GET /api/v1/notifications/unread-count";
    expect(count(f, key)).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(count(f, key)).toBe(2);
    Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(180_000);
    });
    expect(count(f, key)).toBe(2);
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await waitFor(() => expect(count(f, key)).toBe(3));
  });
});

describe("halaman notifikasi", () => {
  it("preferensi tersimpan (kanal + jam tenang) dan validasi jam tenang", async () => {
    const f = setup();
    window.history.pushState(null, "", "/notifications/preferences");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Preferensi notifikasi" })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("checkbox", { name: "Persetujuan: Email" }));
    fireEvent.change(screen.getByLabelText("Mulai"), { target: { value: "22:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Isi jam mulai dan selesai");
    expect(count(f, "PUT /api/v1/notifications/preferences")).toBe(0);

    fireEvent.change(screen.getByLabelText("Selesai"), { target: { value: "06:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Simpan" }));
    expect(await screen.findByText("Preferensi tersimpan.")).toBeInTheDocument();
    const put = f.calls.find((c) => c.key === "PUT /api/v1/notifications/preferences");
    expect(put?.body).toEqual({ items: [{ event_type: "approval.requested", in_app: true, email: false }] });
    expect(f.calls.find((c) => c.key === "PUT /api/v1/notifications/quiet-hours")?.body).toEqual({ start: "22:00", end: "06:00", timezone: "Asia/Jakarta" });
    expect(screen.queryByRole("note")).toBeNull();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("alamat yang belum terbukti: preferensi menjelaskan kenapa email tidak datang dan cara memperbaikinya", async () => {
    setup({ "GET /api/v1/notifications/preferences": () => jsonResponse(200, { items: [], email_verified: false }) });
    window.history.pushState(null, "", "/notifications/preferences");
    render(<App />);
    expect(await screen.findByRole("note")).toHaveTextContent(/a@example\.com belum diverifikasi.*bukan milik Anda.*Lupa kata sandi\?/);
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("halaman daftar memuat dan tanpa pelanggaran axe", async () => {
    setup();
    window.history.pushState(null, "", "/notifications");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Notifikasi" })).toBeInTheDocument();
    expect(await screen.findByText("Persetujuan baru")).toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
  });
});
