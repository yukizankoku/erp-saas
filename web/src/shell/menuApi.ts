import { ApiError } from "@erp/api-client";
import type { ApiClient } from "@erp/api-client";

import { safeLink } from "../notifications/api";
import type { MenuNode } from "./menu";

/**
 * Klien `GET /api/v1/modules/menu` (PR #100, ADR 0012 B): modul aktif ∩ permission `view` user, disaring
 * company aktif. Respons diperlakukan sebagai data tak tepercaya: node yang bentuknya salah dibuang dan
 * `route` hanya diterima bila path internal relatif (lihat `safeLink`).
 */
const MAX_DEPTH = 4;
const MAX_NODES = 500;
const KEY_RE = /^[a-z0-9_.-]{1,100}$/;
const LABEL_RE = /^[a-z0-9_.-]{1,150}$/;

interface LooseClient {
  GET(path: string): Promise<{ data?: unknown }>;
}

export async function fetchMenu(client: ApiClient["client"]): Promise<MenuNode[]> {
  const { data } = await (client as unknown as LooseClient).GET("/api/v1/modules/menu");
  return sanitizeMenu(data);
}

/** Backend belum memasang endpoint (404) → shell memakai menu statis. Error lain → menu minimal. */
export const isMenuUnavailable = (e: unknown): boolean => e instanceof ApiError && e.status === 404;

export function sanitizeMenu(raw: unknown): MenuNode[] {
  const budget = { left: MAX_NODES };
  return sanitizeList(raw, 1, budget);
}

function sanitizeList(raw: unknown, depth: number, budget: { left: number }): MenuNode[] {
  if (!Array.isArray(raw) || depth > MAX_DEPTH) return [];
  const out: MenuNode[] = [];
  for (const item of raw) {
    if (budget.left <= 0) break;
    const node = sanitizeNode(item, depth, budget);
    if (node) out.push(node);
  }
  return out.sort((a, b) => a.order - b.order);
}

function sanitizeNode(raw: unknown, depth: number, budget: { left: number }): MenuNode | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  const { key, label, module, icon, order } = r;
  if (typeof key !== "string" || !KEY_RE.test(key)) return null;
  if (typeof label !== "string" || !LABEL_RE.test(label)) return null;
  if (typeof module !== "string" || !KEY_RE.test(module)) return null;
  budget.left -= 1;
  const route = typeof r.route === "string" ? safeLink(r.route) : null;
  const children = sanitizeList(r.children, depth + 1, budget);
  // Daun tanpa rute valid tidak bisa dibuka; grup tanpa anak tidak berguna.
  if (!route && children.length === 0) return null;
  return {
    key,
    label,
    module,
    icon: typeof icon === "string" && KEY_RE.test(icon) ? icon : "box",
    order: typeof order === "number" && Number.isFinite(order) ? order : 0,
    route: children.length ? null : route,
    ...(typeof r.model === "string" && KEY_RE.test(r.model) && !children.length ? { model: r.model } : {}),
    children,
  };
}
