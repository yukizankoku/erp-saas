import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { composeMenu } from "./MenuContext";
import { sanitizeMenu } from "./menuApi";

const SERVER_MENU = [
  {
    key: "org", label: "menu.org", module: "org", icon: "building", order: 20, route: null,
    children: [
      { key: "org.company", label: "menu.org.company", module: "org", icon: "building", order: 10, route: "/org/companies", children: [] },
      { key: "org.branch", label: "menu.org.branch", module: "org", icon: "building", order: 20, route: "/org/branches", children: [] },
    ],
  },
  { key: "audit.log", label: "menu.audit.log", module: "audit", icon: "history", order: 10, route: "/audit", children: [] },
];

describe("sanitizeMenu", () => {
  it("menerima bentuk backend dan mengurutkan per order", () => {
    const out = sanitizeMenu(SERVER_MENU);
    expect(out.map((n) => n.key)).toEqual(["audit.log", "org"]);
    expect(out[1]!.children.map((n) => n.route)).toEqual(["/org/companies", "/org/branches"]);
  });

  it("membuang node rusak, rute eksternal, dan grup kosong", () => {
    const out = sanitizeMenu([
      { key: "x", label: "menu.x", module: "x", icon: "box", order: 1, route: "https://evil.example/", children: [] },
      { key: "y", label: "menu.y", module: "y", icon: "box", order: 2, route: "javascript:alert(1)", children: [] },
      { key: "z", label: "<b>", module: "z", icon: "box", order: 3, route: "/z", children: [] },
      { key: "g", label: "menu.g", module: "g", icon: "box", order: 4, route: null, children: [{ key: 1 }] },
      null,
      "str",
      { key: "ok", label: "menu.ok", module: "ok", icon: "../x", order: "9", route: "//evil", children: [] },
      { key: "ok2", label: "menu.ok2", module: "ok", icon: "../x", order: Number.NaN, route: "/ok2", children: [] },
    ]);
    expect(out).toEqual([{ key: "ok2", label: "menu.ok2", module: "ok", icon: "box", order: 0, route: "/ok2", children: [] }]);
    expect(sanitizeMenu({ items: [] })).toEqual([]);
    expect(sanitizeMenu(undefined)).toEqual([]);
  });

  it("model halaman generik diterima hanya pada daun dan bila bentuknya kunci", () => {
    const leaf = { key: "a.b", label: "menu.a.b", module: "a", icon: "box", order: 1, route: "/a/b", children: [] };
    expect(sanitizeMenu([{ ...leaf, model: "a.b" }])[0]!.model).toBe("a.b");
    for (const model of ["../secret", 1, null]) expect(sanitizeMenu([{ ...leaf, model }])[0]!.model).toBeUndefined();
    expect(sanitizeMenu([{ ...leaf, route: null, model: "a.b", children: [leaf] }])[0]!.model).toBeUndefined();
  });

  it("membatasi kedalaman", () => {
    let node: Record<string, unknown> = { key: "leaf", label: "menu.leaf", module: "m", icon: "box", order: 0, route: "/leaf", children: [] };
    for (let i = 0; i < 6; i++) node = { key: `g${i}`, label: "menu.g", module: "m", icon: "box", order: 0, route: null, children: [node] };
    expect(sanitizeMenu([node])).toEqual([]);
  });

  it("composeMenu selalu diawali Beranda, grup dev hanya bila diminta", () => {
    expect(composeMenu([], false).map((n) => n.key)).toEqual(["home"]);
    expect(composeMenu(sanitizeMenu(SERVER_MENU), true).map((n) => n.key)).toEqual(["home", "audit.log", "org", "dev"]);
  });
});

describe("menu shell dari server", () => {
  beforeEach(() => {
    localStorage.clear();
    window.history.pushState(null, "", "/");
  });

  it("sidebar memakai GET /modules/menu dan rute daun menampilkan placeholder", async () => {
    const api = mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
      "GET /api/v1/modules/menu": () => jsonResponse(200, SERVER_MENU),
    });
    vi.stubGlobal("fetch", api);
    window.history.pushState(null, "", "/org/companies");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Perusahaan" })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: /menu/i });
    expect(within(nav).getByText("Log Audit")).toBeInTheDocument();
    expect(within(nav).queryByText("Penjualan")).toBeNull();
    expect(api.calls.find((c) => c.key === "GET /api/v1/modules/menu")?.auth).toMatch(/^Bearer /);
  });

  it("rute yang tidak ada di menu server → 404", async () => {
    vi.stubGlobal("fetch", mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
      "GET /api/v1/modules/menu": () => jsonResponse(200, SERVER_MENU),
    }));
    window.history.pushState(null, "", "/org/secret");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: /tidak ditemukan|404/i })).toBeInTheDocument();
  });

  it("404 (endpoint belum ada) → STATIC_MENU", async () => {
    vi.stubGlobal("fetch", mockApi({ "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN) }));
    render(<App />);
    await screen.findByRole("heading", { level: 1 });
    const nav = screen.getByRole("navigation", { name: /menu/i });
    expect(await within(nav).findByText("Penjualan")).toBeInTheDocument();
  });

  it("403 → hanya Beranda (tanpa menu statis)", async () => {
    vi.stubGlobal("fetch", mockApi({
      "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN),
      "GET /api/v1/modules/menu": () => problem(403, "auth.forbidden"),
    }));
    render(<App />);
    await screen.findByRole("heading", { level: 1 });
    const nav = screen.getByRole("navigation", { name: /menu/i });
    expect(await within(nav).findByText("Beranda")).toBeInTheDocument();
    expect(within(nav).queryByText("Penjualan")).toBeNull();
  });
});
