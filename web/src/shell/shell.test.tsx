import axe from "axe-core";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { App } from "../App";
import { jsonResponse, mockApi, TOKEN } from "../auth/test-utils";

const FAVORITES = `erp.user.${TOKEN.user.id}.favorites`;

beforeEach(() => {
  vi.stubGlobal("fetch", mockApi({ "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN) }));
  localStorage.clear();
  window.history.pushState(null, "", "/");
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.density;
});

const ctrlK = () => fireEvent.keyDown(document, { key: "k", ctrlKey: true });

async function setup() {
  const r = render(<App />);
  await screen.findByRole("heading", { level: 1 });
  // Menu server (mock 404) → jatuh ke STATIC_MENU secara asinkron.
  await screen.findByRole("button", { name: /^Penjualan/ });
  return r;
}

describe("command palette", () => {
  it("Ctrl+K membuka, memfilter, panah memilih, Enter menavigasi", async () => {
    await setup();
    ctrlK();
    const input = await screen.findByRole("combobox");
    expect(input).toHaveFocus();
    const all = screen.getAllByRole("option").length;

    fireEvent.change(input, { target: { value: "stok" } });
    const opts = screen.getAllByRole("option");
    expect(opts.length).toBeGreaterThan(0);
    expect(opts.length).toBeLessThan(all);
    expect(opts[0]).toHaveTextContent(/Stok/);

    fireEvent.change(input, { target: { value: "" } });
    expect(screen.getAllByRole("option")[0]).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(screen.getAllByRole("option")[1]).toHaveAttribute("aria-selected", "true");
    expect(input).toHaveAttribute("aria-activedescendant", screen.getAllByRole("option")[1]!.id);
    fireEvent.keyDown(input, { key: "ArrowUp" });
    fireEvent.keyDown(input, { key: "ArrowUp" }); // wrap ke opsi terakhir
    expect(screen.getAllByRole("option").at(-1)).toHaveAttribute("aria-selected", "true");

    fireEvent.change(input, { target: { value: "stok" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(window.location.pathname).toBe("/inventory/stock");
    expect(await screen.findByRole("heading", { level: 1, name: "Stok" })).toBeInTheDocument();
  });

  it("palet berisi 'Sesi perangkat' dan menavigasi ke /account/sessions", async () => {
    await setup();
    ctrlK();
    const input = await screen.findByRole("combobox");
    fireEvent.change(input, { target: { value: "sesi perangkat" } });
    expect(screen.getAllByRole("option")).toHaveLength(1);
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(window.location.pathname).toBe("/account/sessions"));
  });

  it("Esc menutup palet", async () => {
    await setup();
    ctrlK();
    const dialog = await screen.findByRole("dialog");
    fireEvent.keyDown(within(dialog).getByRole("combobox"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("tanpa hasil menampilkan pesan kosong", async () => {
    await setup();
    ctrlK();
    fireEvent.change(await screen.findByRole("combobox"), { target: { value: "zzzzz" } });
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(screen.getAllByText("Tidak ada hasil").length).toBeGreaterThan(0);
  });

  it("aksi mengganti tema", async () => {
    await setup();
    ctrlK();
    const input = await screen.findByRole("combobox");
    fireEvent.change(input, { target: { value: "tema" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("tanpa pelanggaran axe critical/serious", async () => {
    await setup();
    ctrlK();
    await screen.findByRole("dialog");
    expect(await seriousViolations(document.body)).toEqual([]);
  });
});

describe("sidebar", () => {
  it("menciut dan meluas", async () => {
    await setup();
    const nav = screen.getByRole("navigation", { name: "Menu utama" });
    expect(within(nav).getByRole("searchbox")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ciutkan menu" }));
    expect(within(nav).queryByRole("searchbox")).toBeNull();
    expect(within(nav).getByRole("link", { name: "Penjualan" })).toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: "Perluas menu" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(within(nav).getByRole("searchbox")).toBeInTheDocument();
  });

  it("favorit tersimpan di localStorage dan tampil di bagian Favorit", async () => {
    await setup();
    fireEvent.click(screen.getByRole("button", { name: "Tambah Stok ke favorit" }));
    expect(JSON.parse(localStorage.getItem(FAVORITES)!)).toEqual(["inventory.stock"]);
    expect(screen.getByRole("heading", { name: "Favorit" })).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "Hapus Stok dari favorit" })[0]!);
    expect(screen.queryByRole("heading", { name: "Favorit" })).toBeNull();
    expect(JSON.parse(localStorage.getItem(FAVORITES)!)).toEqual([]);
  });

  it("kotak cari menyaring menu", async () => {
    await setup();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "jurnal" } });
    const nav = screen.getByRole("navigation", { name: "Menu utama" });
    expect(within(nav).getByRole("link", { name: "Jurnal" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Stok" })).toBeNull();
  });

  it("panah atas/bawah memindahkan fokus, panah kiri/kanan menutup/membuka grup", async () => {
    await setup();
    const search = screen.getByRole("searchbox");
    search.focus();
    fireEvent.keyDown(search, { key: "ArrowDown" });
    expect(screen.getByRole("link", { name: "Beranda" })).toHaveFocus();
    const group = screen.getByRole("button", { name: /^Penjualan/ });
    group.focus();
    expect(group).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(group, { key: "ArrowLeft" });
    expect(group).toHaveAttribute("aria-expanded", "false");
    fireEvent.keyDown(group, { key: "ArrowRight" });
    expect(group).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(group, { key: "ArrowDown" });
    expect(screen.getByRole("link", { name: "Pesanan Penjualan" })).toHaveFocus();
  });

  it("tanpa pelanggaran axe critical/serious", async () => {
    await setup();
    expect(await seriousViolations(document.body)).toEqual([]);
  });
});

describe("tombol pencarian global", () => {
  // jsdom tak punya canvas; tanpanya aturan di bawah tak pernah mengevaluasi (deteksi ikon-ligatur).
  beforeEach(() => {
    const ctx = {
      canvas: document.createElement("canvas"),
      measureText: () => ({ width: 30 }),
      fillText: () => {},
      clearRect: () => {},
      getImageData: () => ({ data: new Uint8ClampedArray(4).fill(255) }),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
  });
  afterEach(() => vi.restoreAllMocks());

  // Aturan axe ini eksperimental (mati secara default), jadi dijalankan eksplisit (issue #179).
  it.each(["id", "en"])("nama aksesibel memuat teks yang terlihat (%s)", async (locale) => {
    localStorage.setItem("erp.locale", locale);
    render(<App />);
    const button = (await screen.findByText(locale === "id" ? "Cari atau jalankan perintah…" : "Search or run a command…")).closest("button")!;
    const res = await axe.run(button, { runOnly: { type: "rule", values: ["label-content-name-mismatch"] } });
    expect(res.violations).toEqual([]);
    expect(res.incomplete).toEqual([]);
    // Tanpa aria-label aturan tak berlaku, jadi cek juga nama vs teks terlihat secara langsung.
    // jsdom tak menerapkan CSS: span khusus mobile ("Pencarian global") ikut terbaca.
    const [hint, global] = locale === "id" ? ["Cari atau jalankan perintah…", "Pencarian global"] : ["Search or run a command…", "Global search"];
    expect(button).toHaveAccessibleName(new RegExp(`^${global}\\s*${hint}\\s*Ctrl K$`));
  });
});

describe("tema & kepadatan", () => {
  it("toggle di menu profil mengubah atribut root", async () => {
    await setup();
    fireEvent.click(screen.getByRole("button", { name: "Menu profil" }));
    fireEvent.click(screen.getByRole("switch", { name: "Tema: Gelap" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.click(screen.getByRole("switch", { name: "Kepadatan: Kompak" }));
    expect(document.documentElement.dataset.density).toBe("compact");
    fireEvent.click(screen.getByRole("switch", { name: "Tema: Gelap" }));
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("breadcrumb mengikuti rute", async () => {
    window.history.pushState(null, "", "/accounting/journals");
    await act(async () => { render(<App />); });
    const bc = await screen.findByRole("navigation", { name: "Jejak halaman" });
    expect(within(bc).getByText("Akuntansi")).toBeInTheDocument();
    expect(within(bc).getByText("Jurnal")).toHaveAttribute("aria-current", "page");
  });
});
