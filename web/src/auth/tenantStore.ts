import { userKey } from "./userStorage";

/** Tenant terakhir yang dipakai: hanya ID (bukan token/rahasia), per pengguna di browser ini; aman bila storage tak tersedia. */
const keyOf = (userId: string) => userKey({ user: { id: userId }, activeTenantId: null }, "lastTenant");
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function readLastTenant(userId: string): string | null {
  try {
    const v = localStorage.getItem(keyOf(userId));
    return v && UUID.test(v) ? v : null;
  } catch {
    return null;
  }
}

export function writeLastTenant(userId: string, id: string): void {
  try {
    localStorage.setItem(keyOf(userId), id);
  } catch {
    /* storage diblokir: abaikan */
  }
}

export function clearLastTenant(userId: string): void {
  try {
    localStorage.removeItem(keyOf(userId));
  } catch {
    /* abaikan */
  }
}

const CHANNEL = "erp.tenant";
/** Pengenal tab ini agar sinyal buatan sendiri diabaikan (BroadcastChannel mengirim ke instance lain di tab yang sama). */
const TAB_ID = Math.random().toString(36).slice(2);
const SIGNAL_KEY = "erp.tenantSignal";

/** Siarkan "tenant berganti" ke tab lain: hanya ID tenant (tanpa token). BroadcastChannel, fallback event `storage`. */
export function broadcastTenantSwitch(tenantId: string): void {
  try {
    if (typeof BroadcastChannel !== "undefined") {
      const ch = new BroadcastChannel(CHANNEL);
      ch.postMessage({ type: "switched", tenantId, from: TAB_ID });
      ch.close();
      return;
    }
  } catch {
    /* jatuh ke storage */
  }
  try {
    localStorage.setItem(SIGNAL_KEY, `${tenantId}:${Date.now()}`);
  } catch {
    /* abaikan */
  }
}

/** Dengarkan sinyal dari tab lain; kembalikan fungsi pembatal. */
export function onTenantSwitched(cb: (tenantId: string) => void): () => void {
  let ch: BroadcastChannel | null = null;
  try {
    if (typeof BroadcastChannel !== "undefined") {
      ch = new BroadcastChannel(CHANNEL);
      ch.onmessage = (e: MessageEvent) => {
        const d = e.data as { type?: unknown; tenantId?: unknown; from?: unknown } | null;
        if (d?.type === "switched" && typeof d.tenantId === "string" && d.from !== TAB_ID) cb(d.tenantId);
      };
    }
  } catch {
    ch = null;
  }
  const onStorage = (e: StorageEvent) => {
    if (e.key === SIGNAL_KEY && e.newValue) cb(e.newValue.split(":")[0] ?? "");
  };
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener("storage", onStorage);
    ch?.close();
  };
}

/** Klaim `tid` dari access token — hanya untuk tampilan/pemilihan; server tetap memverifikasi token. */
export function tenantIdFromToken(token: string): string | null {
  try {
    const part = token.split(".")[1];
    if (!part) return null;
    const json = atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="));
    const tid = (JSON.parse(json) as { tid?: unknown }).tid;
    return typeof tid === "string" ? tid : null;
  } catch {
    return null;
  }
}
