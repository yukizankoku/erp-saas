/**
 * Preferensi tampilan di localStorage, dengan pemiliknya di dalam kunci: di komputer bersama, pengguna
 * berikutnya tidak melihat favorit atau tampilan tersimpan milik pengguna sebelumnya (#353), dan tidak mulai
 * di perusahaan atau tenant pilihannya (#365, #373).
 */
const PREFIX = "erp.user.";
/** Kunci lama tanpa pemilik: dihapus, bukan dipindahkan, karena pemiliknya tidak diketahui. */
const UNOWNED = /^erp\.(favorites$|views\.|cols\.|activeCompany\.|lastTenantId$)/;

interface Owner {
  user: { id: string } | null;
  activeTenantId: string | null;
}

/** Berlaku di semua tenant pengguna itu. Tanpa sesi (halaman contoh) pemiliknya "demo". */
export const userKey = (auth: Owner | null, name: string) => `${PREFIX}${auth?.user?.id ?? "demo"}.${name}`;

/** Hanya berlaku di tenant yang sedang aktif. */
export const tenantUserKey = (auth: Owner | null, name: string) => userKey(auth, `${auth?.activeTenantId ?? "-"}.${name}`);

export function dropUnownedPrefs(): void {
  try {
    for (const key of Object.keys(localStorage)) if (UNOWNED.test(key)) localStorage.removeItem(key);
  } catch {
    /* penyimpanan diblokir */
  }
}
