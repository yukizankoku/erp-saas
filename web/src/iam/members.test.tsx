import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";

const API = "/api/v1/iam/members";
const uid = (n: string) => `0192a000-0000-7000-8000-0000000000${n}`;
const [M1, M2, CASHIER_ID, ADMIN_ID, CO_A, CO_B, BRANCH, WAREHOUSE] = ["01", "02", "a1", "a2", "c1", "c2", "b1", "d1"].map(uid) as [string, string, string, string, string, string, string, string];
const PROBE = `PUT ${API}/00000000-0000-0000-0000-000000000000/roles`;

const CASHIER = { id: CASHIER_ID, name: "Kasir", template_key: "cashier", grants_all: false, permissions: ["org.branch.view", "org.branch.edit"] };
const ADMIN = { id: ADMIN_ID, name: "Kepala Toko", template_key: null, grants_all: false, permissions: ["org.company.view"] };
const MEMBER = {
  id: M1,
  user_id: uid("e1"),
  full_name: "Budi Santoso",
  email: "budi@example.com",
  status: "active",
  scope_all: false,
  scopes: [
    { company_id: CO_A, branch_id: null, warehouse_id: null },
    { company_id: CO_B, branch_id: BRANCH, warehouse_id: null },
  ],
  roles: [CASHIER],
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  version: 3,
};
type MemberFixture = Omit<typeof MEMBER, "roles"> & { roles: { id: string; name: string; template_key: string | null; grants_all: boolean; permissions: string[] }[] };
const listItem = ({ id, user_id, full_name, email, status, scope_all, roles, version }: MemberFixture) => ({ id, user_id, full_name, email, status, scope_all, roles, version });
const page = (items: unknown[], has_more = false) => jsonResponse(200, { items, page: 1, page_size: 50, has_more, total: items.length, total_exact: true, groups_truncated: false });
const company = (id: string, legal_name: string) => ({ id, code: legal_name, legal_name, version: 1 });

type Handlers = Record<string, (r: Request) => Response | Promise<Response>>;

function setup(handlers: Handlers = {}, path = `/iam/members?id=${M1}`) {
  const ifMatch: Record<string, string | null> = {};
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => page([company(CO_A, "PT Alfa"), company(CO_B, "PT Beta")]),
    "GET /api/v1/org/branches": (r) => page(new URL(r.url).searchParams.get("company_id") === CO_B ? [{ id: BRANCH, name: "Bandung" }] : []),
    "GET /api/v1/org/warehouses": (r) => page(new URL(r.url).searchParams.get("company_id") === CO_B ? [{ id: WAREHOUSE, name: "Gudang Timur" }] : []),
    "GET /api/v1/iam/roles": () => page([ADMIN, CASHIER].map((r) => ({ ...r, description: "", updated_at: "2026-12-01T00:00:00Z", version: 1 }))),
    [`GET ${API}`]: () => page([listItem(MEMBER)]),
    [`GET ${API}/${M1}`]: () => jsonResponse(200, MEMBER),
    "GET /api/v1/iam/invitations": () => page([]),
    "POST /api/v1/iam/invitations": () => problem(403, "permission.denied"), // uji izin; lihat invitations.test.tsx
    [PROBE]: () => problem(428, "request.precondition_required"), // uji izin, tidak menulis
    ...handlers,
  });
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
      ifMatch[`${req.method} ${new URL(req.url).pathname}`] = req.headers.get("if-match");
      return f(input, init);
    }),
  );
  window.history.pushState(null, "", path);
  const view = render(<App />);
  const of = (key: string) => f.calls.filter((c) => c.key === key);
  return { view, of, ifMatch };
}
const button = (name: string) => screen.findByRole("button", { name });
const press = async (name: string) => fireEvent.click(await button(name));
const pick = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Daftar anggota", () => {
  it("menampilkan peran, akses data, dan status; lolos axe", async () => {
    const owner: MemberFixture = { ...MEMBER, id: M2, full_name: "Siti Owner", status: "inactive", roles: [{ ...ADMIN, name: "Owner", grants_all: true }] };
    const f = setup({ [`GET ${API}`]: () => page([listItem(MEMBER), listItem(owner)]) }, "/iam/members");
    const budi = (await screen.findByText("Budi Santoso")).closest("tr") as HTMLElement;
    for (const text of ["budi@example.com", "Kasir", "Terbatas", "Aktif"]) expect(within(budi).getByText(text)).toBeInTheDocument();
    const siti = screen.getByText("Siti Owner").closest("tr") as HTMLElement;
    for (const text of ["Owner", "Semua data", "Nonaktif"]) expect(within(siti).getByText(text)).toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("mencari dan memfilter lewat server; filter bertahan saat kembali dari detail", async () => {
    const f = setup({}, "/iam/members");
    await screen.findByText("Budi Santoso");
    pick("Cari nama atau email", " budi ");
    pick("Status", "active");
    await waitFor(() => expect(f.of(`GET ${API}`).at(-1)?.search).toBe("?page=1&page_size=50&q=budi&status=active"));
    fireEvent.click(await screen.findByRole("link", { name: "Lihat anggota Budi Santoso" }));
    expect(await screen.findByRole("heading", { name: "Budi Santoso" })).toHaveFocus();
    fireEvent.click(screen.getByRole("link", { name: "Kembali ke daftar anggota" }));
    expect(await screen.findByLabelText("Cari nama atau email")).toHaveValue(" budi ");
  });

  it("403 menyembunyikan tabel dan filter", async () => {
    setup({ [`GET ${API}`]: () => problem(403, "permission.denied") }, "/iam/members");
    expect(await screen.findByRole("alert")).toHaveTextContent("Anda tidak memiliki izin untuk tindakan ini.");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Status")).not.toBeInTheDocument();
  });
});

describe("Detail anggota", () => {
  it("menampilkan isi peran dan akses data dengan nama; lolos axe", async () => {
    const f = setup();
    expect(await screen.findByText("PT Beta: cabang Bandung")).toBeInTheDocument();
    expect(screen.getByText("PT Alfa: seluruh perusahaan")).toBeInTheDocument();
    expect(screen.getByText("Bawaan")).toBeInTheDocument();
    expect(screen.getByText("Lihat, Ubah")).toBeInTheDocument();
    // Hanya company yang punya baris cabang/gudang yang dimuat unitnya.
    expect(f.of("GET /api/v1/org/branches").map((c) => c.search)).toEqual([expect.stringContaining(CO_B)]);
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("foto anggota dimuat dari endpoint anggota itu; tanpa foto tampil inisial", async () => {
    vi.stubGlobal("createImageBitmap", async () => ({ width: 1, height: 1, close: vi.fn() }));
    const PHOTO = `GET ${API}/${M1}/photo`;
    const f = setup({
      [`GET ${API}/${M1}`]: () => jsonResponse(200, { ...MEMBER, photo_updated_at: "2026-12-29T10:00:00Z" }),
      [PHOTO]: () => new Response("jpeg", { status: 200, headers: { "content-type": "image/jpeg" } }),
    });
    await screen.findByText("budi@example.com");
    await waitFor(() => expect(f.of(PHOTO)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByText("BS")).toBeNull());
    f.view.unmount();
    const plain = setup();
    expect(await screen.findByText("BS")).toBeInTheDocument();
    expect(plain.of(PHOTO)).toHaveLength(0);
  });

  it("mengganti peran dengan If-Match dan menampilkan isi tiap pilihan", async () => {
    const f = setup({ [`PUT ${API}/${M1}/roles`]: () => jsonResponse(200, { ...MEMBER, roles: [ADMIN], version: 4 }) });
    await press("Ubah peran anggota");
    fireEvent.click(await screen.findByRole("checkbox", { name: "Kepala Toko" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Kasir" }));
    expect(screen.getByText("Isi peran Kepala Toko")).toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
    await press("Simpan peran");
    expect(await screen.findByText("Peran anggota disimpan.")).toBeInTheDocument();
    expect(f.of(`PUT ${API}/${M1}/roles`).at(-1)?.body).toEqual({ role_ids: [ADMIN_ID] });
    expect(f.ifMatch[`PUT ${API}/${M1}/roles`]).toBe('"3"');
  });

  it("tanpa izin lihat peran: peran yang dimiliki tetap bisa dicabut", async () => {
    const f = setup({ "GET /api/v1/iam/roles": () => problem(403, "permission.denied"), [`PUT ${API}/${M1}/roles`]: () => problem(403, "permission.denied") });
    await press("Ubah peran anggota");
    const form = await screen.findByRole("form", { name: "Ubah peran anggota" });
    expect(await within(form).findByText(/hanya peran yang sudah dimiliki/)).toBeInTheDocument();
    fireEvent.click(within(form).getByRole("checkbox", { name: "Kasir" }));
    expect(within(form).getByText(/tidak bisa membuka menu apa pun/)).toBeInTheDocument();
    await press("Simpan peran");
    expect(await within(form).findByText("Anda tidak memiliki izin untuk tindakan ini.")).toBeInTheDocument();
    expect(f.of(`PUT ${API}/${M1}/roles`).at(-1)?.body).toEqual({ role_ids: [] });
  });

  it("mengubah akses data; pilihan yang belum ditambahkan menahan simpan", async () => {
    const f = setup({ [`PUT ${API}/${M1}/scopes`]: () => jsonResponse(200, { ...MEMBER, version: 4 }) });
    await press("Ubah akses data");
    fireEvent.click(screen.getByRole("button", { name: "Hapus akses PT Alfa: seluruh perusahaan" }));
    // Label "Perusahaan" juga dipakai pemilih company di bilah atas.
    fireEvent.change(within(screen.getByRole("form", { name: "Ubah akses data" })).getByLabelText("Perusahaan"), { target: { value: CO_B } });
    await screen.findByRole("option", { name: "Gudang Timur" });
    pick("Cabang atau gudang", `warehouse:${WAREHOUSE}`);
    await press("Simpan akses data");
    expect(await screen.findByRole("alert")).toHaveTextContent(/Klik Tambah/);
    expect(f.of(`PUT ${API}/${M1}/scopes`)).toHaveLength(0);
    await press("Tambah");
    expect(screen.getByText("PT Beta: gudang Gudang Timur")).toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
    await press("Simpan akses data");
    expect(await screen.findByText("Akses data disimpan.")).toBeInTheDocument();
    expect(f.of(`PUT ${API}/${M1}/scopes`)[0]?.body).toEqual({
      scope_all: false,
      scopes: [
        { company_id: CO_B, branch_id: BRANCH, warehouse_id: null },
        { company_id: CO_B, branch_id: null, warehouse_id: WAREHOUSE },
      ],
    });
  });

  it("semua data mengirim daftar kosong", async () => {
    const f = setup({ [`PUT ${API}/${M1}/scopes`]: () => jsonResponse(200, { ...MEMBER, scope_all: true, scopes: [], version: 4 }) });
    await press("Ubah akses data");
    fireEvent.click(screen.getByRole("checkbox", { name: /Semua data/ }));
    await press("Simpan akses data");
    expect(await screen.findByText("Semua data")).toBeInTheDocument();
    expect(f.of(`PUT ${API}/${M1}/scopes`)[0]?.body).toEqual({ scope_all: true, scopes: [] });
  });

  it("konflik versi memuat ulang data dan menutup form", async () => {
    let fresh = MEMBER;
    const f = setup({
      [`GET ${API}/${M1}`]: () => jsonResponse(200, fresh),
      [`PUT ${API}/${M1}/roles`]: () => {
        fresh = { ...MEMBER, full_name: "Budi Baru", version: 9 };
        return problem(409, "record.version_conflict");
      },
    });
    await press("Ubah peran anggota");
    const before = f.of(`GET ${API}/${M1}`).length;
    await press("Simpan peran");
    expect(await screen.findByText(/telah diubah oleh pengguna lain/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Budi Baru" })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Ubah peran anggota" })).not.toBeInTheDocument();
    expect(f.of(`GET ${API}/${M1}`)).toHaveLength(before + 1);
  });

  it("menonaktifkan setelah konfirmasi, lalu bisa diaktifkan lagi", async () => {
    let now = MEMBER;
    const set = (status: string) => () => {
      now = { ...now, status, version: now.version + 1 };
      return jsonResponse(200, { id: M1, user_id: MEMBER.user_id, status, version: now.version });
    };
    const f = setup({ [`GET ${API}/${M1}`]: () => jsonResponse(200, now), [`POST ${API}/${M1}/suspend`]: set("inactive"), [`POST ${API}/${M1}/reactivate`]: set("active") });
    await press("Nonaktifkan");
    const dialog = await screen.findByRole("dialog", { name: "Nonaktifkan Budi Santoso?" });
    expect(within(dialog).queryByText(/setelah paket aktif/)).not.toBeInTheDocument();
    expect(f.of(`POST ${API}/${M1}/suspend`)).toHaveLength(0);
    const confirm = within(dialog).getByRole("button", { name: "Nonaktifkan" });
    await waitFor(() => expect(confirm).toBeEnabled());
    fireEvent.click(confirm);
    expect(await screen.findByText("Anggota dinonaktifkan.")).toBeInTheDocument();
    await press("Aktifkan lagi");
    expect(await screen.findByText("Anggota diaktifkan lagi.")).toBeInTheDocument();
    expect(await button("Nonaktifkan")).toBeInTheDocument();
  });

  it("paket baca-saja: hanya menonaktifkan, dan konfirmasinya menyebut akibatnya", async () => {
    setup({ [PROBE]: () => problem(403, "plan.read_only") });
    await press("Nonaktifkan");
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Anggota ini baru bisa diaktifkan lagi setelah paket aktif.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Batal" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText(/anggota hanya bisa dinonaktifkan/)).toBeInTheDocument();
    for (const name of ["Ubah peran anggota", "Ubah akses data"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });

  it("paket berakhir setelah halaman dibuka: konfirmasi memakai status terbaru", async () => {
    let ended = false;
    setup({ [PROBE]: () => (ended ? problem(403, "plan.read_only") : problem(428, "request.precondition_required")) });
    await button("Ubah peran anggota");
    ended = true;
    await press("Nonaktifkan");
    expect(await within(await screen.findByRole("dialog")).findByText(/setelah paket aktif/)).toBeInTheDocument();
  });

  it("galat menonaktifkan (409 Owner terakhir) tampil di dialog", async () => {
    setup({ [`POST ${API}/${M1}/suspend`]: () => problem(409, "iam.last_owner") });
    await press("Nonaktifkan");
    const confirm = within(await screen.findByRole("dialog")).getByRole("button", { name: "Nonaktifkan" });
    await waitFor(() => expect(confirm).toBeEnabled());
    fireEvent.click(confirm);
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("minimal satu Owner aktif");
  });

  it.each([
    ["tanpa izin ubah", { [PROBE]: () => problem(403, "permission.denied") }],
    ["akun sendiri", { [`GET ${API}/${M1}`]: () => jsonResponse(200, { ...MEMBER, user_id: TOKEN.user.id }) }],
  ] as [string, Handlers][])("%s: tombol tulis tersembunyi", async (name, handlers) => {
    const f = setup(handlers);
    await screen.findByText("PT Beta: cabang Bandung");
    await waitFor(() => expect(f.of(PROBE).length).toBeGreaterThan(0));
    await act(() => new Promise((done) => setTimeout(done, 30))); // hasil uji izin sudah diterapkan
    for (const label of ["Nonaktifkan", "Ubah peran anggota", "Ubah akses data"]) expect(screen.queryByRole("button", { name: label })).not.toBeInTheDocument();
    expect(screen.queryByText(/Ini akun Anda/) !== null).toBe(name === "akun sendiri");
  });
});
