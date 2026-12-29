import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { BRANCH_META_PATH, branchMeta } from "../org/metaFixtures";

const B1 = "0192a000-0000-7000-8000-0000000000b1";
const C1 = "0192a000-0000-7000-8000-000000000001";
const BR = "/api/v1/org/branches";
const HISTORY = `GET /api/v1/audit/records/branches/${B1}`;
const BRANCH = { id: B1, version: 3, company_id: C1, code: "JKT", name: "Jakarta", address: "", timezone: null };

const withPanel = () => {
  const m = branchMeta();
  return { ...m, endpoints: { ...m.endpoints, audit_entity_type: "branches" }, panels: [{ key: "audit" }, { key: "unknown" }] };
};
const event = (n: number, changes: Record<string, unknown>) => ({
  id: `0192a000-0000-7000-8000-00000000e00${n}`, occurred_at: "2026-12-01T03:00:00Z", action: "update", entity_type: "branches",
  entity_id: B1, company_id: C1, actor_user_id: null, actor_name: `Aktor ${n}`, source: "ui", ip: null, user_agent: null, changes,
});

function setup(meta: unknown, history?: (r: Request) => Response) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
    [BRANCH_META_PATH]: () => jsonResponse(200, meta),
    "GET /api/v1/org/companies": () => jsonResponse(200, { items: [{ id: C1, code: "C1", legal_name: "PT Alfa" }], page: 1, page_size: 50, has_more: false }),
    [`GET ${BR}`]: () => jsonResponse(200, { items: [BRANCH], page: 1, page_size: 50, has_more: false }),
    [`GET ${BR}/${B1}`]: () => jsonResponse(200, BRANCH),
    ...(history ? { [HISTORY]: history } : {}),
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", "/org/branches");
  render(<App />);
  return f;
}
const edit = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Ubah JKT" }));
  await screen.findByDisplayValue("Jakarta");
};
const calls = (f: ReturnType<typeof setup>) => f.calls.filter((c) => c.key === HISTORY);

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Panel riwayat", () => {
  it("menampilkan aktor, label field, lama → baru, dan memuat halaman berikutnya", async () => {
    const f = setup(withPanel(), (r) =>
      new URL(r.url).searchParams.get("cursor") === "c2"
        ? jsonResponse(200, { items: [event(2, { code: "JK", deleted_at: { old: "2026-12-01", new: null }, delete_batch_id: "b1" })], next_cursor: null })
        : jsonResponse(200, { items: [event(1, { name: { old: "Jkt", new: "Jakarta" }, x_raw: "v" })], next_cursor: "c2" }),
    );
    await edit();
    const panel = await screen.findByRole("complementary", { name: "Riwayat" });
    expect(await within(panel).findByText(/Aktor 1/)).toBeInTheDocument();
    const lines = () => within(panel).getAllByRole("listitem").map((li) => li.textContent);
    expect(lines()).toContain("Nama cabang: Jkt → Jakarta");
    expect(lines()).toContain("x_raw: v");
    fireEvent.click(within(panel).getByRole("button", { name: "Muat lagi" }));
    expect(await within(panel).findByText(/Aktor 2/)).toBeInTheDocument();
    expect(within(panel).getByText(/Aktor 1/)).toBeInTheDocument();
    expect(within(panel).queryByText(/delete/)).not.toBeInTheDocument(); // kolom sistem
    await waitFor(() => expect(within(panel).queryByRole("button", { name: "Muat lagi" })).not.toBeInTheDocument());
    await waitFor(() => expect(calls(f)).toHaveLength(2));
  });

  it("tidak ada tanpa panel di metadata", async () => {
    const f = setup(branchMeta());
    await edit();
    expect(screen.queryByRole("complementary", { name: "Riwayat" })).not.toBeInTheDocument();
    expect(calls(f)).toHaveLength(0);
  });

  it("tidak ada pada record baru", async () => {
    const f = setup(withPanel());
    await screen.findByRole("button", { name: "Simpan" });
    expect(screen.queryByRole("complementary", { name: "Riwayat" })).not.toBeInTheDocument();
    expect(calls(f)).toHaveLength(0);
  });

  it.each([
    [403, "iam.permission_denied", "Anda tidak berhak melihat log audit."],
    [404, "not_found", "Log audit gagal dimuat."],
  ])("galat %i tampil sebagai pesan", async (status, code, message) => {
    setup(withPanel(), () => problem(status, code));
    await edit();
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByDisplayValue("Jakarta")).toBeInTheDocument();
  });
});
