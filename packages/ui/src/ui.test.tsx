import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it } from "vitest";

import { Badge, Button, Dialog, DialogContent, DialogTrigger, Tabs, TabsContent, TabsList, TabsTrigger } from "./components";
import { getDensity, getTheme, initTheme, setDensity, setTheme } from "./theme";

beforeEach(() => {
  localStorage.clear();
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.density;
});

describe("tema & kepadatan", () => {
  it("menulis atribut data-* di root dan menyimpannya", () => {
    setTheme("dark");
    setDensity("compact");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.documentElement.dataset.density).toBe("compact");
    expect(getTheme()).toBe("dark");
    expect(getDensity()).toBe("compact");
    delete document.documentElement.dataset.theme;
    delete document.documentElement.dataset.density;
    initTheme();
    expect(getTheme()).toBe("dark");
    expect(getDensity()).toBe("compact");
  });
  it("default terang & nyaman", () => {
    initTheme();
    expect(getTheme()).toBe("light");
    expect(getDensity()).toBe("comfortable");
  });
});

describe("komponen dasar", () => {
  it("Button bertipe button secara default & Badge tampil", () => {
    render(
      <>
        <Button>Simpan</Button>
        <Badge tone="success">Disetujui</Badge>
      </>,
    );
    expect(screen.getByRole("button", { name: "Simpan" })).toHaveAttribute("type", "button");
    expect(screen.getByText("Disetujui")).toBeInTheDocument();
  });
  it("Dialog tidak menyisipkan <style> (CSP style-src 'self') dan menutup saat latar diklik", async () => {
    render(
      <Dialog defaultOpen>
        <DialogContent title="Judul">isi</DialogContent>
      </Dialog>,
    );
    expect(screen.getByRole("dialog", { name: "Judul" })).toBeInTheDocument();
    expect(document.querySelectorAll("style")).toHaveLength(0);
    const overlay = document.querySelector("[data-dialog-overlay]")!;
    await new Promise((r) => setTimeout(r)); // Radix memasang pendengar klik luar pada tick berikutnya
    fireEvent.pointerDown(overlay);
    fireEvent.click(overlay);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("Dialog yang dibuka lewat state mengembalikan fokus ke tombol pembukanya, kecuali fokus sudah dipindah", async () => {
    function Page({ onClose }: { onClose?: () => void }) {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button onClick={() => setOpen(true)}>Hapus</button>
          <button>Lain</button>
          <Dialog open={open} onOpenChange={(o) => { setOpen(o); if (!o) onClose?.(); }}><DialogContent title="Judul">isi</DialogContent></Dialog>
        </>
      );
    }
    const view = render(<Page />);
    const opener = screen.getByRole("button", { name: "Hapus" });
    opener.focus();
    fireEvent.click(opener);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(opener).toHaveFocus());

    view.rerender(<Page onClose={() => setTimeout(() => screen.getByRole("button", { name: "Lain" }).focus())} />);
    fireEvent.click(opener);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Lain" })).toHaveFocus());
    await new Promise((done) => setTimeout(done, 20));
    expect(screen.getByRole("button", { name: "Lain" })).toHaveFocus();
  });

  it("Dialog terbuka dari trigger dan menutup dengan Esc", () => {
    render(
      <Dialog>
        <DialogTrigger>Buka</DialogTrigger>
        <DialogContent title="Judul">isi</DialogContent>
      </Dialog>,
    );
    fireEvent.click(screen.getByText("Buka"));
    expect(screen.getByRole("dialog", { name: "Judul" })).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it("Tabs menampilkan panel aktif", () => {
    render(
      <Tabs defaultValue="a">
        <TabsList>
          <TabsTrigger value="a">A</TabsTrigger>
          <TabsTrigger value="b">B</TabsTrigger>
        </TabsList>
        <TabsContent value="a">isi A</TabsContent>
        <TabsContent value="b">isi B</TabsContent>
      </Tabs>,
    );
    expect(screen.getByText("isi A")).toBeInTheDocument();
    expect(screen.queryByText("isi B")).toBeNull();
  });
});
