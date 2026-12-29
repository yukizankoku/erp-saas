import { useSyncExternalStore } from "react";

import { tenantIdFromToken } from "../auth/tenantStore";

/**
 * Penolakan `403 plan.read_only` terakhir per tenant (ADR 0020 §6), dicatat klien API untuk banner shell. Kuncinya tenant
 * pemilik request, jadi respons basi dari tenant lama tidak memengaruhi tenant aktif. `blocked` = permintaan baca pun
 * ditolak (hanya terjadi pada tenant yang diarsipkan/menunggu penghapusan).
 */
export interface PlanSignal {
  blocked: boolean;
}

const signals = new Map<string | null, PlanSignal>();
/** Naik tiap pembuangan: penolakan yang body-nya baru selesai dibaca sesudahnya (mis. setelah logout) diabaikan. */
let generation = 0;
const listeners = new Set<() => void>();

const notify = (): void => listeners.forEach((l) => l());

export function clearPlanSignal(): void {
  generation += 1;
  signals.clear();
  notify();
}

/** Penolakannya milik tenant pengundang, bukan tenant yang sedang aktif. */
const OTHER_TENANT = /^\/api\/v1\/iam\/invitations\/(accept|register)$/;

/** Periksa salinan respons 403; tidak pernah melempar dan tidak memakai body respons asli. */
export async function notePlanDenial(req: Request, res: Response): Promise<void> {
  if (res.status !== 403 || OTHER_TENANT.test(new URL(req.url).pathname)) return;
  const mine = generation;
  try {
    const body = (await res.clone().json()) as { code?: unknown } | null;
    if (mine !== generation || body?.code !== "plan.read_only") return;
    const tenantId = tenantIdFromToken((req.headers.get("Authorization") ?? "").replace(/^Bearer /, ""));
    const prev = signals.get(tenantId);
    const blocked = req.method === "GET" || Boolean(prev?.blocked);
    if (prev?.blocked === blocked) return;
    signals.set(tenantId, { blocked });
    notify();
  } catch {
    /* body bukan JSON: bukan penolakan paket */
  }
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
};

export function usePlanSignal(tenantId: string | null): PlanSignal | null {
  return useSyncExternalStore(subscribe, () => signals.get(tenantId) ?? null);
}
