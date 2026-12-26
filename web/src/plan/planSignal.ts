import { useSyncExternalStore } from "react";

import { tenantIdFromToken } from "../auth/tenantStore";

/**
 * Penolakan `403 plan.read_only` terakhir (ADR 0020 §6), dicatat klien API untuk banner shell. Terikat tenant pemilik
 * request, jadi respons basi dari tenant lama tidak memengaruhi tenant aktif. `blocked` = permintaan baca pun ditolak
 * (hanya terjadi pada tenant yang diarsipkan/menunggu penghapusan).
 */
export interface PlanSignal {
  tenantId: string | null;
  blocked: boolean;
}

let current: PlanSignal | null = null;
const listeners = new Set<() => void>();

function set(next: PlanSignal | null): void {
  if (current === next) return;
  current = next;
  listeners.forEach((l) => l());
}

export const clearPlanSignal = (): void => set(null);

/** Periksa salinan respons 403; tidak pernah melempar dan tidak memakai body respons asli. */
export async function notePlanDenial(req: Request, res: Response): Promise<void> {
  if (res.status !== 403) return;
  try {
    const body = (await res.clone().json()) as { code?: unknown } | null;
    if (body?.code !== "plan.read_only") return;
    const tenantId = tenantIdFromToken((req.headers.get("Authorization") ?? "").replace(/^Bearer /, ""));
    const same = current?.tenantId === tenantId ? current : null;
    const blocked = req.method === "GET" || Boolean(same?.blocked);
    if (same?.blocked === blocked) return;
    set({ tenantId, blocked });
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
  const signal = useSyncExternalStore(subscribe, () => current);
  return signal && signal.tenantId === tenantId ? signal : null;
}
