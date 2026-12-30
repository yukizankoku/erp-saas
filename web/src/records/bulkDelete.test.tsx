import { ApiError } from "@erp/api-client";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { seriousViolations } from "../axe";
import { I18nProvider } from "../i18n-context";
import { BULK_MAX, BulkDelete } from "./BulkDelete";
import type { Row } from "./meta";

const make = (n: number): Row[] => Array.from({ length: n }, (_, i) => ({ id: `r${i + 1}`, code: `K${i + 1}`, version: 1 }));
const fail = (status: number, code: string, fieldErrors: { loc: string[]; msg: string; type: string }[] = []) => new ApiError({ status, code, fieldErrors });

function setup(rows: Row[], remove: (row: Row) => Promise<void>) {
  const onDone = vi.fn();
  render(<I18nProvider><BulkDelete rows={rows} titleOf={(r) => String(r.code)} remove={remove} onDone={onDone} /></I18nProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Hapus yang dipilih" }));
  const confirm = () => fireEvent.click(screen.getByRole("button", { name: `Hapus ${rows.length} data` }));
  const close = async () => fireEvent.click(await screen.findByRole("button", { name: "Tutup" }));
  return { onDone, confirm, close };
}

describe("hapus massal", () => {
  it("menyebut data yang akan dihapus; Batal tidak menghapus apa pun", async () => {
    const remove = vi.fn(async () => undefined);
    const { onDone } = setup(make(2), remove);
    const dialog = await screen.findByRole("dialog", { name: "Hapus 2 data?" });
    expect(within(dialog).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["K1", "K2"]);
    expect(await seriousViolations(document.body)).toEqual([]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Batal" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(remove).not.toHaveBeenCalled();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("penolakan per baris disebut alasannya dan tidak menghentikan yang lain", async () => {
    const rows = make(8);
    const refused: Record<string, ApiError> = {
      K2: fail(409, "record.in_use", [{ loc: ["used_by", "warehouses"], msg: "", type: "" }]),
      K3: fail(409, "record.version_conflict"),
      K4: fail(403, "scope.denied"),
    };
    let active = 0;
    let peak = 0;
    const remove = vi.fn(async (row: Row) => {
      peak = Math.max(peak, ++active);
      await new Promise((r) => setTimeout(r, 1));
      active--;
      if (refused[String(row.code)]) throw refused[String(row.code)]!;
    });
    const { onDone, confirm, close } = setup(rows, remove);
    confirm();
    expect(await screen.findByText("5 data dipindahkan ke Recycle Bin.")).toBeInTheDocument();
    const failed = within(screen.getByRole("list", { name: "3 data tidak bisa dihapus:" })).getAllByRole("listitem").map((li) => li.textContent);
    expect(failed).toHaveLength(3);
    expect(failed.find((x) => x?.startsWith("K2"))).toMatch(/\(Gudang\)$/);
    expect(remove).toHaveBeenCalledTimes(8);
    expect(peak).toBe(4);
    await close();
    const [deleted, rest] = onDone.mock.calls[0] as [Row[], Row[]];
    expect(deleted.map((r) => r.code).sort()).toEqual(["K1", "K5", "K6", "K7", "K8"]);
    expect(rest).toEqual([]);
  });

  it("izin dicabut di tengah jalan: berhenti, dan yang belum diproses tetap dipilih", async () => {
    const rows = make(20);
    const remove = vi.fn(async (row: Row) => {
      if (Number(String(row.code).slice(1)) >= 5) throw fail(403, "permission.denied");
    });
    const { onDone, confirm, close } = setup(rows, remove);
    confirm();
    expect(await screen.findByText("16 data belum diproses dan masih dipilih.")).toBeInTheDocument();
    expect(remove.mock.calls.length).toBeLessThanOrEqual(8);
    await close();
    const [deleted, rest] = onDone.mock.calls[0] as [Row[], Row[]];
    expect(deleted).toHaveLength(4);
    expect(rest.map((r) => r.code)).toEqual(rows.slice(4).map((r) => r.code));
  });

  it("Hentikan: yang sedang berjalan diselesaikan, sisanya tidak dikirim", async () => {
    const waiting: (() => void)[] = [];
    const remove = vi.fn(() => new Promise<void>((done) => waiting.push(done)));
    const { onDone, confirm, close } = setup(make(10), remove);
    confirm();
    fireEvent.click(await screen.findByRole("button", { name: "Hentikan" }));
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    waiting.forEach((done) => done());
    expect(await screen.findByText("6 data belum diproses dan masih dipilih.")).toBeInTheDocument();
    expect(remove).toHaveBeenCalledTimes(4);
    await close();
    expect((onDone.mock.calls[0] as [Row[], Row[]])[1]).toHaveLength(6);
  });

  it("lebih dari batas: tidak bisa dimulai", () => {
    render(<I18nProvider><BulkDelete rows={make(BULK_MAX + 1)} titleOf={String} remove={vi.fn()} onDone={vi.fn()} /></I18nProvider>);
    expect(screen.getByRole("button", { name: "Hapus yang dipilih" })).toBeDisabled();
    expect(screen.getByText("Paling banyak 200 baris sekaligus.")).toBeInTheDocument();
  });
});
