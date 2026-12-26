import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";

const mod = (key: string, o: Record<string, unknown> = {}) => ({
  key,
  name: `module.${key}`,
  version: "1.0.0",
  icon: "gear",
  core: false,
  depends_on: [],
  enabled: true,
  company_enabled: null,
  ...o,
});
const MODS = [mod("org", { core: true }), mod("currency", { depends_on: ["org"] }), mod("approval", { enabled: false })];
const LIST = "GET /api/v1/modules";
const PUT_CUR = "PUT /api/v1/modules/currency/enabled";
const PUT_APP = "PUT /api/v1/modules/approval/enabled";

function setup(handlers: Record<string, (r: Request) => Response> = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [LIST]: () => jsonResponse(200, MODS),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/settings/modules");
  return f;
}

beforeEach(() => localStorage.clear());

describe("Halaman modul", () => {
  it("menampilkan daftar, badge core, dependensi, dan lolos axe", async () => {
    setup();
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Modul" })).toBeInTheDocument();
    const row = (await screen.findByText("Organisasi")).closest("tr")!;
    expect(within(row).getByText("Inti")).toBeInTheDocument();
    expect(screen.getByText("org")).toBeInTheDocument();
    expect(screen.queryByText("Aktif (company)")).not.toBeInTheDocument();
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("modul core tidak bisa ditoggle", async () => {
    setup();
    render(<App />);
    await screen.findByText("Organisasi");
    expect(screen.getByRole("switch", { name: "Aktifkan Organisasi untuk tenant" })).toBeDisabled();
    expect(screen.getByRole("switch", { name: "Aktifkan Mata Uang untuk tenant" })).toBeEnabled();
  });

  it("mengaktifkan memanggil PUT {enabled:true} lalu memuat ulang", async () => {
    const f = setup({ [PUT_APP]: () => jsonResponse(200, mod("approval")) });
    render(<App />);
    fireEvent.click(await screen.findByRole("switch", { name: "Aktifkan Approval untuk tenant" }));
    await waitFor(() => expect(f.calls.filter((c) => c.key === LIST).length).toBe(2));
    expect(f.calls.find((c) => c.key === PUT_APP)?.body).toEqual({ enabled: true });
  });

  it("menonaktifkan meminta konfirmasi dulu", async () => {
    const f = setup({ [PUT_CUR]: () => jsonResponse(200, mod("currency", { enabled: false })) });
    render(<App />);
    fireEvent.click(await screen.findByRole("switch", { name: "Aktifkan Mata Uang untuk tenant" }));
    expect(await screen.findByText("Nonaktifkan modul?")).toBeInTheDocument();
    expect(f.calls.some((c) => c.key === PUT_CUR)).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Nonaktifkan" }));
    await waitFor(() => expect(f.calls.some((c) => c.key === PUT_CUR)).toBe(true));
    expect(f.calls.find((c) => c.key === PUT_CUR)?.body).toEqual({ enabled: false });
  });

  it("membatalkan konfirmasi tidak memanggil PUT", async () => {
    const f = setup();
    render(<App />);
    fireEvent.click(await screen.findByRole("switch", { name: "Aktifkan Mata Uang untuk tenant" }));
    fireEvent.click(await screen.findByRole("button", { name: "Batal" }));
    await waitFor(() => expect(screen.queryByText("Nonaktifkan modul?")).not.toBeInTheDocument());
    expect(f.calls.some((c) => c.key.startsWith("PUT"))).toBe(false);
  });

  it("403 pada simpan dan pada daftar ditangani", async () => {
    setup({ [PUT_APP]: () => problem(403, "permission.denied") });
    const first = render(<App />);
    fireEvent.click(await screen.findByRole("switch", { name: "Aktifkan Approval untuk tenant" }));
    expect(await screen.findByText("Anda tidak memiliki izin untuk mengubah modul.")).toBeInTheDocument();
    first.unmount();

    setup({ [LIST]: () => problem(403, "permission.denied") });
    render(<App />);
    expect(await screen.findByText("Anda tidak memiliki izin untuk melihat modul.")).toBeInTheDocument();
  });

  it("error validasi/konflik dari server dipetakan ke pesan i18n", async () => {
    setup({ [PUT_APP]: () => problem(409, "module.dependency_missing") });
    render(<App />);
    fireEvent.click(await screen.findByRole("switch", { name: "Aktifkan Approval untuk tenant" }));
    expect(await screen.findByText("Aktifkan modul yang dibutuhkan terlebih dahulu.")).toBeInTheDocument();
  });

  it("422 menampilkan pesan error", async () => {
    setup({ [PUT_APP]: () => jsonResponse(422, { code: "validation", title: "x", errors: [] }, "application/problem+json") });
    render(<App />);
    fireEvent.click(await screen.findByRole("switch", { name: "Aktifkan Approval untuk tenant" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
