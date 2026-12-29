import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import { PHOTO_SIDE, toProfilePhoto } from "./photo";

const ME_PHOTO = "/api/v1/auth/me/photo";
const V1 = "2026-12-29T10:00:00Z";
const V2 = "2026-12-29T11:00:00Z";
const user = (photo_updated_at: string | null) => ({ ...TOKEN.user, photo_updated_at });
const jpeg = () => new Response("jpeg-server", { status: 200, headers: { "content-type": "image/jpeg" } });

// jsdom tidak punya pengolah gambar: catat yang digambar saja.
const drawImage = vi.fn();
const decode = vi.fn(async () => ({ width: 400, height: 300, close: vi.fn() }));

beforeEach(() => {
  drawImage.mockClear();
  decode.mockClear();
  vi.stubGlobal("createImageBitmap", decode);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage, fillRect: vi.fn() } as unknown as RenderingContext as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done, type) => done(new Blob(["jpeg-kecil"], { type })));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function open(photo: string | null, handlers: Parameters<typeof mockApi>[0] = {}) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, { ...TOKEN, user: user(photo) }),
    [`GET ${ME_PHOTO}`]: jpeg,
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.replaceState(null, "", "/account/profile");
  render(<App />);
  return f;
}
const profile = async () => within(await screen.findByRole("region", { name: "Profil saya" }));
const pick = (file: File) => fireEvent.change(screen.getByLabelText("Pilih foto"), { target: { files: [file] } });
const FILE = new File(["png"], "saya.png", { type: "image/png" });

describe("Foto profil", () => {
  it("tanpa foto: inisial tampil dan foto tidak diminta", async () => {
    const f = open(null);
    const view = await profile();
    expect(view.getByText("AT")).toBeInTheDocument();
    expect(view.queryByRole("button", { name: "Hapus foto" })).toBeNull();
    expect(f.calls.some((c) => c.key === `GET ${ME_PHOTO}`)).toBe(false);
    expect(await seriousViolations(document.body)).toEqual([]);
  });

  it("memilih foto: dikirim sebagai JPEG kecil, lalu halaman dan menu memakai foto baru", async () => {
    let type: string | null = null;
    const f = open(null, {
      [`PUT ${ME_PHOTO}`]: (r) => {
        type = r.headers.get("content-type");
        return jsonResponse(200, user(V2));
      },
    });
    const view = await profile();
    pick(FILE);
    expect(await view.findByRole("status")).toHaveTextContent("Foto disimpan.");
    expect(type).toBe("image/jpeg");
    expect(f.calls.find((c) => c.key === `PUT ${ME_PHOTO}`)?.body).toBe("jpeg-kecil"); // bukan berkas aslinya
    await waitFor(() => expect(view.queryByText("AT")).toBeNull());
    expect(f.calls.filter((c) => c.key === `GET ${ME_PHOTO}`)).toHaveLength(2); // halaman + tombol menu
    expect(view.getByRole("button", { name: "Hapus foto" })).toBeEnabled();
  });

  it("menghapus foto: kembali ke inisial", async () => {
    open(V1, { [`DELETE ${ME_PHOTO}`]: () => jsonResponse(200, user(null)) });
    const view = await profile();
    await waitFor(() => expect(view.queryByText("AT")).toBeNull());
    fireEvent.click(view.getByRole("button", { name: "Hapus foto" }));
    expect(await view.findByRole("status")).toHaveTextContent("Foto dihapus.");
    expect(view.getByText("AT")).toBeInTheDocument();
  });

  it("berkas yang bukan gambar ditolak sebelum dikirim; galat server ditampilkan", async () => {
    const f = open(null, { [`PUT ${ME_PHOTO}`]: () => problem(429, "auth.too_many_attempts") });
    const view = await profile();
    decode.mockRejectedValueOnce(new DOMException("bad", "InvalidStateError"));
    pick(new File(["x"], "catatan.txt"));
    expect(await view.findByRole("alert")).toHaveTextContent("tidak bisa dibaca sebagai gambar");
    expect(f.calls.some((c) => c.key === `PUT ${ME_PHOTO}`)).toBe(false);
    pick(FILE);
    await waitFor(() => expect(view.getByRole("alert")).not.toHaveTextContent("tidak bisa dibaca"));
    expect(f.calls.some((c) => c.key === `PUT ${ME_PHOTO}`)).toBe(true);
    expect(view.getByText("AT")).toBeInTheDocument();
  });

  it("foto gagal dimuat: inisial tetap tampil", async () => {
    const f = open(V1, { [`GET ${ME_PHOTO}`]: () => problem(404, "auth.photo_not_found") });
    const view = await profile();
    await waitFor(() => expect(f.calls.some((c) => c.key === `GET ${ME_PHOTO}`)).toBe(true));
    expect(view.getByText("AT")).toBeInTheDocument();
  });

  it("dipotong persegi di tengah", async () => {
    await toProfilePhoto(FILE);
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 50, 0, 300, 300, 0, 0, PHOTO_SIDE, PHOTO_SIDE);
  });
});
