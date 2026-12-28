import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";

const API = "/api/v1/iam/roles";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const R2 = "0192a000-0000-7000-8000-0000000000a2";
const NIL = "00000000-0000-0000-0000-000000000000";
const ROLE = {
  id: R1,
  name: "Kasir Toko",
  description: "Kasir",
  template_key: null as string | null,
  grants_all: false,
  permissions: ["iam.role.view", "org.branch.view"],
  updated_at: "2026-12-01T00:00:00Z",
  version: 4,
};
const OWNER = { ...ROLE, id: R2, name: "Owner", template_key: "owner", grants_all: true, permissions: [] };
const MENUS = [
  { module: "iam", menu: "role", label_key: "iam.role", actions: ["view", "edit"] },
  { module: "org", menu: "branch", label_key: "org.branch", actions: ["view", "create"] },
];
const page = (items: unknown[], has_more = false) => jsonResponse(200, { items, page: 1, page_size: 50, has_more });

type Handlers = Record<string, (r: Request) => Response | Promise<Response>>;

function setup(handlers: Handlers = {}, path = "/iam/roles") {
  const writes: { key: string; ifMatch: string | null; body: unknown }[] = [];
  const all: Handlers = {
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    "GET /api/v1/org/companies": () => page([]),
    "GET /api/v1/iam/permissions": () => jsonResponse(200, MENUS),
    [`GET ${API}`]: () => page([ROLE, OWNER]),
    [`GET ${API}/${R1}`]: () => jsonResponse(200, ROLE),
    [`GET ${API}/${R2}`]: () => jsonResponse(200, OWNER),
    // uji izin (tidak menulis): body kosong / tanpa If-Match
    [`POST ${API}`]: () => problem(422, "request.invalid"),
    [`PATCH ${API}/${NIL}`]: () => problem(428, "request.precondition_required"),
    [`DELETE ${API}/${NIL}`]: () => problem(428, "request.precondition_required"),
    ...handlers,
  };
  const f = mockApi(all);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
      if (req.method !== "GET") {
        const text = await req.clone().text();
        writes.push({ key: `${req.method} ${new URL(req.url).pathname}`, ifMatch: req.headers.get("if-match"), body: text ? JSON.parse(text) : null });
      }
      return f(input, init);
    }),
  );
  window.history.pushState(null, "", path);
  const view = render(<App />);
  const count = (key: string) => f.calls.filter((c) => c.key === key).length;
  return { view, writes, count };
}

/** Handler POST: probe (body `{}`) → 422, pembuatan sungguhan → `real`. */
const onCreate = (real: () => Response) => async (r: Request) => (Object.keys((await r.clone().json()) as object).length ? real() : problem(422, "request.invalid"));

const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const openEdit = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Ubah peran" }));
  return screen.getByRole("form", { name: "Ubah peran" });
};

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Peran", () => {
  it("menampilkan daftar dengan jumlah izin dan penanda bawaan, lolos axe", async () => {
    const f = setup();
    await screen.findByRole("form", { name: "Tambah peran" });
    const row = screen.getByRole("cell", { name: "Kasir Toko" }).closest("tr") as HTMLElement;
    expect(within(row).getByRole("cell", { name: "2" })).toBeInTheDocument();
    expect(within(row).queryByText("Bawaan")).not.toBeInTheDocument();
    const owner = screen.getByRole("cell", { name: "Owner" }).closest("tr") as HTMLElement;
    expect(within(owner).getByText("Semua izin")).toBeInTheDocument();
    expect(within(owner).getByText("Bawaan")).toBeInTheDocument();
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("detail mengelompokkan izin per menu", async () => {
    const f = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Lihat peran Kasir Toko" }));
    const section = await screen.findByRole("region", { name: "Detail peran" });
    await within(section).findByText("Cabang");
    expect(within(section).getAllByRole("term").map((e) => e.textContent)).toEqual(["Peran", "Cabang"]);
    expect(within(section).getAllByRole("definition").map((e) => e.textContent)).toEqual(["Lihat", "Lihat"]);
    expect(await seriousViolations(f.view.container)).toEqual([]);
  });

  it("membuat peran lalu memuat ulang daftar", async () => {
    const created = { ...ROLE, id: R1, name: "Gudang Malam" };
    const f = setup({ [`POST ${API}`]: onCreate(() => jsonResponse(201, created)), [`GET ${API}/${R1}`]: () => jsonResponse(200, created) });
    const form = await screen.findByRole("form", { name: "Tambah peran" });
    type(within(form).getByLabelText("Nama peran"), "  Gudang Malam ");
    fireEvent.click(within(within(form).getByRole("group", { name: "Cabang" })).getByLabelText("Tambah"));
    click("Buat peran");
    expect(await screen.findByText("Peran dibuat.")).toBeInTheDocument();
    expect(f.writes.at(-1)?.body).toEqual({ name: "Gudang Malam", description: "", permissions: ["org.branch.create"] });
    await waitFor(() => expect(f.count(`GET ${API}`)).toBe(2));
    expect(window.location.search).toBe(`?id=${R1}`);
  });

  it("nama bentrok (409) tampil di form tanpa memuat ulang", async () => {
    const f = setup({ [`POST ${API}`]: onCreate(() => problem(409, "iam.role_name_conflict")) });
    const form = await screen.findByRole("form", { name: "Tambah peran" });
    type(within(form).getByLabelText("Nama peran"), "Owner");
    click("Buat peran");
    expect(await within(form).findByRole("alert")).toHaveTextContent("Role lain sudah memakai nama ini");
    expect(f.count(`GET ${API}`)).toBe(1);
  });

  it("mengubah nama dan izin dengan If-Match; hanya field yang berubah dikirim", async () => {
    const f = setup({ [`PATCH ${API}/${R1}`]: () => jsonResponse(200, { ...ROLE, name: "Kasir Utama", version: 5 }) }, `/iam/roles?id=${R1}`);
    const form = await openEdit();
    type(within(form).getByLabelText("Nama peran"), "Kasir Utama");
    fireEvent.click(within(within(form).getByRole("group", { name: "Peran" })).getByLabelText("Ubah"));
    click("Simpan perubahan");
    expect(await screen.findByText("Peran disimpan.")).toBeInTheDocument();
    const patch = f.writes.find((w) => w.key === `PATCH ${API}/${R1}`);
    expect(patch?.ifMatch).toBe('"4"');
    expect(patch?.body).toEqual({ name: "Kasir Utama", permissions: ["iam.role.view", "org.branch.view", "iam.role.edit"] });
    expect(screen.getByRole("cell", { name: "Kasir Utama" })).toBeInTheDocument();
  });

  it("peran Owner: tanpa daftar centang dan tidak mengirim permissions", async () => {
    const f = setup({ [`PATCH ${API}/${R2}`]: () => jsonResponse(200, { ...OWNER, name: "Pemilik" }) }, `/iam/roles?id=${R2}`);
    const form = await openEdit();
    expect(within(form).queryByRole("checkbox")).not.toBeInTheDocument();
    type(within(form).getByLabelText("Nama peran"), "Pemilik");
    click("Simpan perubahan");
    await screen.findByText("Peran disimpan.");
    expect(f.writes.find((w) => w.key === `PATCH ${API}/${R2}`)?.body).toEqual({ name: "Pemilik" });
  });

  it("konflik versi: memuat ulang data dan menampilkan pesan", async () => {
    let fresh = ROLE;
    const f = setup(
      {
        [`GET ${API}/${R1}`]: () => jsonResponse(200, fresh),
        [`PATCH ${API}/${R1}`]: () => {
          fresh = { ...ROLE, name: "Diubah Orang", version: 5 };
          return problem(409, "record.version_conflict");
        },
      },
      `/iam/roles?id=${R1}`,
    );
    const form = await openEdit();
    type(within(form).getByLabelText("Nama peran"), "Punyaku");
    click("Simpan perubahan");
    expect(await screen.findByText(/Peran telah diubah oleh pengguna lain/)).toBeInTheDocument();
    await waitFor(() => expect(f.count(`GET ${API}/${R1}`)).toBe(2));
    await waitFor(() => expect(f.count(`GET ${API}`)).toBe(2));
    expect(await within(screen.getByRole("region", { name: "Detail peran" })).findByText("Diubah Orang")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Ubah peran" })).not.toBeInTheDocument();
  });

  it("403 saat simpan dan 403 daftar tampil sebagai galat", async () => {
    const f = setup({ [`PATCH ${API}/${R1}`]: () => problem(403, "permission.denied") }, `/iam/roles?id=${R1}`);
    const form = await openEdit();
    type(within(form).getByLabelText("Nama peran"), "Lain");
    click("Simpan perubahan");
    expect(await within(form).findByRole("alert")).toHaveTextContent("Anda tidak memiliki izin untuk tindakan ini.");
    f.view.unmount();
    setup({ [`GET ${API}`]: () => problem(403, "permission.denied") });
    expect(await screen.findByRole("alert")).toHaveTextContent("Anda tidak memiliki izin untuk tindakan ini.");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  it("422 menandai field nama", async () => {
    setup({
      [`POST ${API}`]: onCreate(() =>
        jsonResponse(422, { code: "request.invalid", title: "x", errors: [{ loc: ["body", "name"], msg: "bad", type: "value_error" }] }, "application/problem+json"),
      ),
    });
    const form = await screen.findByRole("form", { name: "Tambah peran" });
    type(within(form).getByLabelText("Nama peran"), "X");
    click("Buat peran");
    await waitFor(() => expect(within(form).getByLabelText("Nama peran")).toHaveAttribute("aria-invalid", "true"));
  });

  it("tanpa izin tulis: tombol dan form tulis tersembunyi", async () => {
    setup({ [`POST ${API}`]: () => problem(403, "permission.denied"), [`PATCH ${API}/${NIL}`]: () => problem(403, "permission.denied") }, `/iam/roles?id=${R1}`);
    const section = await screen.findByRole("region", { name: "Detail peran" });
    await within(section).findByText("Cabang");
    expect(screen.queryByRole("button", { name: "Ubah peran" })).not.toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  it("menghapus peran setelah konfirmasi, dengan If-Match, lalu kembali ke daftar", async () => {
    let gone = false;
    const f = setup(
      {
        [`GET ${API}`]: () => page(gone ? [OWNER] : [ROLE, OWNER]),
        [`DELETE ${API}/${R1}`]: () => {
          gone = true;
          return new Response(null, { status: 204 });
        },
      },
      `/iam/roles?id=${R1}`,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Hapus peran" }));
    const dialog = await screen.findByRole("dialog", { name: "Hapus peran Kasir Toko?" });
    expect(dialog).toHaveTextContent("tidak bisa dipulihkan");
    expect(f.count(`DELETE ${API}/${R1}`)).toBe(0); // belum dikonfirmasi
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus peran" }));
    expect(await screen.findByText("Peran Kasir Toko dihapus.")).toBeInTheDocument();
    expect(f.writes.filter((w) => w.key === `DELETE ${API}/${R1}`).map((w) => w.ifMatch)).toEqual(['"4"']);
    await waitFor(() => expect(screen.queryByRole("cell", { name: "Kasir Toko" })).not.toBeInTheDocument());
    expect(screen.queryByRole("region", { name: "Detail peran" })).not.toBeInTheDocument();
    expect(window.location.search).toBe("");
  });

  it("peran yang masih dipakai: dialog menyebut tempatnya, lolos axe", async () => {
    const used = ["member", "approval", "custom_field", "lain"].map((code) => ({ loc: ["path", "role_id"], code, msg: `dipakai ${code}` }));
    const f = setup(
      { [`DELETE ${API}/${R1}`]: () => jsonResponse(409, { code: "iam.role_in_use", title: "x", errors: used }, "application/problem+json") },
      `/iam/roles?id=${R1}`,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Hapus peran" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Hapus peran" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Peran ini masih dipakai.");
    expect(within(dialog).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Anggota yang memegang peran ini, termasuk yang nonaktif",
      "Alur persetujuan, atau dokumen yang masih menunggu persetujuan",
      "Field kustom yang hanya bisa dilihat atau diubah peran tertentu",
      "dipakai lain", // jenis baru dari server: pesannya sendiri
    ]);
    expect(await seriousViolations(f.view.baseElement)).toEqual([]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Batal" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("region", { name: "Detail peran" })).toBeInTheDocument();
  });

  it("versi basi saat menghapus: data dimuat ulang, percobaan kedua memakai versi baru", async () => {
    let version = 4;
    const f = setup(
      {
        [`GET ${API}/${R1}`]: () => jsonResponse(200, { ...ROLE, version }),
        [`DELETE ${API}/${R1}`]: (r) => {
          if (r.headers.get("if-match") === '"5"') return new Response(null, { status: 204 });
          version = 5;
          return problem(409, "record.version_conflict");
        },
      },
      `/iam/roles?id=${R1}`,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Hapus peran" }));
    const confirm = () => within(screen.getByRole("dialog")).getByRole("button", { name: "Hapus peran" });
    fireEvent.click(confirm());
    await waitFor(() => expect(f.count(`GET ${API}/${R1}`)).toBe(2));
    expect(within(screen.getByRole("dialog")).getByRole("alert")).toBeInTheDocument();
    await waitFor(() => expect(confirm()).toBeEnabled());
    fireEvent.click(confirm());
    expect(await screen.findByText("Peran Kasir Toko dihapus.")).toBeInTheDocument();
  });

  it("tombol hapus tidak ada untuk Owner dan tanpa izin hapus", async () => {
    const f = setup({}, `/iam/roles?id=${R2}`);
    await screen.findByRole("button", { name: "Ubah peran" });
    expect(screen.queryByRole("button", { name: "Hapus peran" })).not.toBeInTheDocument();
    f.view.unmount();
    setup({ [`DELETE ${API}/${NIL}`]: () => problem(403, "permission.denied") }, `/iam/roles?id=${R1}`);
    await screen.findByRole("button", { name: "Ubah peran" });
    expect(screen.queryByRole("button", { name: "Hapus peran" })).not.toBeInTheDocument();
  });
});
