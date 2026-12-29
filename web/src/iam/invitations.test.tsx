import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";

const API = "/api/v1/iam/invitations";
const uid = (n: string) => `0192a000-0000-7000-8000-0000000000${n}`;
const [INV, ROLE, CO] = [uid("01"), uid("a1"), uid("c1")];
const URL_ = "https://app.example.com/accept-invite#token=tok";
const INVITE = {
  id: INV,
  email: "baru@example.com",
  scope_all: false,
  scopes: [],
  roles: [{ id: ROLE, name: "Kasir", template_key: null, grants_all: false }],
  invited_by_name: "Ani Tester",
  created_at: "2026-12-28T00:00:00Z",
  expires_at: "2099-01-01T03:00:00Z" as string | null,
};
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false });

function setup({ items = [INVITE], probe = () => problem(422, "validation.failed"), handlers = {} }: { items?: (typeof INVITE)[]; probe?: () => Response; handlers?: Record<string, (r: Request) => Response> } = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => page([{ id: CO, code: "A", legal_name: "PT Alfa", version: 1 }]),
    "GET /api/v1/org/branches": () => page([]),
    "GET /api/v1/org/warehouses": () => page([]),
    "GET /api/v1/iam/members": () => page([]),
    "GET /api/v1/iam/roles": () => page([{ ...INVITE.roles[0], permissions: ["org.company.view"], description: "", version: 1 }]),
    [`GET ${API}`]: () => page(items),
    [`POST ${API}`]: () => probe(),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/iam/members");
  const view = render(<App />);
  return { view, of: (key: string) => f.calls.filter((c) => c.key === key) };
}
const press = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));

beforeEach(() => localStorage.clear());
afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "clipboard");
});

describe("Undangan", () => {
  it("menampilkan yang menunggu, kedaluwarsa, dan belum dikirim; lolos axe", async () => {
    const f = setup({
      items: [INVITE, { ...INVITE, id: uid("02"), email: "lama@example.com", expires_at: "2020-01-01T00:00:00Z" }, { ...INVITE, id: uid("03"), email: "draf@example.com", expires_at: null }],
    });
    const row = (email: string) => within(screen.getByText(email).closest("tr") as HTMLElement);
    await screen.findByText("baru@example.com");
    expect(row("baru@example.com").getByText("Kasir")).toBeInTheDocument();
    expect(row("baru@example.com").getByText("Diundang oleh Ani Tester")).toBeInTheDocument();
    expect(row("lama@example.com").getByText("Kedaluwarsa")).toBeInTheDocument();
    expect(row("draf@example.com").getByText("Belum dikirim")).toBeInTheDocument();
    await screen.findByRole("button", { name: "Undang anggota" });
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("mengundang tanpa email: tautan langsung ditampilkan dan disalin", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    let create = () => problem(422, "validation.failed");
    const f = setup({ items: [], probe: () => create(), handlers: { [`POST ${API}/${INV}/link`]: () => jsonResponse(200, { url: URL_, expires_at: INVITE.expires_at }) } });
    await press("Undang anggota");
    create = () => jsonResponse(201, INVITE);
    const email = screen.getByLabelText("Email");
    expect(email).toHaveFocus();
    await press("Buat undangan");
    expect(await screen.findByText("Isi alamat email yang benar.")).toBeInTheDocument();
    fireEvent.change(email, { target: { value: " baru@example.com " } });
    fireEvent.click(await screen.findByRole("checkbox", { name: "Kasir" }));
    const form = within(screen.getByRole("form", { name: "Undang anggota" }));
    const company = form.getByLabelText("Perusahaan"); // shell juga punya pemilih perusahaan
    await within(company).findByRole("option", { name: "PT Alfa" });
    fireEvent.change(company, { target: { value: CO } });
    await press("Buat undangan");
    expect(await screen.findByText(/Klik Tambah untuk pilihan perusahaan/)).toBeInTheDocument();
    await press("Tambah");
    fireEvent.click(screen.getByRole("checkbox", { name: "Kirim undangan lewat email" }));
    expect(await seriousViolations(f.view.container)).toEqual([]);
    await press("Buat undangan");
    expect(await screen.findByLabelText("Tautan (hanya tampil sekali)")).toHaveValue(URL_);
    expect(f.of(`POST ${API}`).at(-1)?.body).toEqual({
      email: "baru@example.com",
      role_ids: [ROLE],
      scope_all: false,
      scopes: [{ company_id: CO, branch_id: null, warehouse_id: null }],
      send_email: false,
    });
    await press("Salin tautan");
    expect(await screen.findByText("Tautan disalin.")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith(URL_);
  });

  it("undangan jadi tetapi tautannya gagal dibuat: galat tampil dan daftar dimuat ulang", async () => {
    let create = () => problem(422, "validation.failed");
    const f = setup({ items: [], probe: () => create(), handlers: { [`POST ${API}/${INV}/link`]: () => problem(429, "rate_limited") } });
    await press("Undang anggota");
    create = () => jsonResponse(201, INVITE);
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "baru@example.com" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Kirim undangan lewat email" }));
    const lists = f.of(`GET ${API}`).length;
    await press("Buat undangan");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Undang anggota" })).not.toBeInTheDocument();
    await waitFor(() => expect(f.of(`GET ${API}`).length).toBeGreaterThan(lists));
  });

  it("gagal menyalin otomatis: tautan dipilih untuk disalin manual", async () => {
    setup({ handlers: { [`POST ${API}/${INV}/link`]: () => jsonResponse(200, { url: URL_, expires_at: INVITE.expires_at }) } });
    await press("Buat tautan undangan untuk baru@example.com");
    await press("Salin tautan");
    expect(await screen.findByText(/Tidak bisa menyalin otomatis/)).toBeInTheDocument();
  });

  it("mengirim ulang dan mencabut; galat server tampil di dialog", async () => {
    let revoke = () => problem(403, "permission.denied");
    const f = setup({ handlers: { [`POST ${API}/${INV}/resend`]: () => jsonResponse(200, INVITE), [`DELETE ${API}/${INV}`]: () => revoke() } });
    await press("Kirim ulang email undangan ke baru@example.com");
    expect(await screen.findByText("Email undangan untuk baru@example.com masuk antrean kirim.")).toBeInTheDocument();
    await press("Cabut undangan baru@example.com");
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "Cabut" }));
    expect(await dialog.findByText("Anda tidak memiliki izin untuk tindakan ini.")).toBeInTheDocument();
    revoke = () => jsonResponse(204);
    fireEvent.click(dialog.getByRole("button", { name: "Cabut" }));
    expect(await screen.findByText("Undangan baru@example.com dicabut.")).toBeInTheDocument();
    expect(f.of(`DELETE ${API}/${INV}`)).toHaveLength(2);
  });

  it("tanpa izin mengundang: hanya daftar, atau tidak tampil bila kosong; paket baca-saja diberi catatan", async () => {
    const first = setup({ probe: () => problem(403, "permission.denied") });
    await screen.findByText("baru@example.com");
    await waitFor(() => expect(first.of(`POST ${API}`)).not.toHaveLength(0));
    expect(screen.queryByRole("button", { name: /undangan|Undang/ })).not.toBeInTheDocument();
    first.view.unmount();
    const second = setup({ items: [], probe: () => problem(403, "permission.denied") });
    await waitFor(() => expect(second.of(`POST ${API}`)).not.toHaveLength(0));
    expect(screen.queryByRole("heading", { name: "Undangan" })).not.toBeInTheDocument();
    second.view.unmount();
    setup({ probe: () => problem(403, "plan.read_only") });
    expect(await screen.findByText(/undangan baru menunggu paket aktif/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /undangan|Undang/ }).map((b) => b.getAttribute("aria-label"))).toEqual(["Cabut undangan baru@example.com"]);
  });
});
