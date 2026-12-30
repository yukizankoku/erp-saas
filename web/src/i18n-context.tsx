import { isLocaleLoaded, loadLocale, resolveLocale, t as translate } from "@erp/i18n";
import type { Locale, Params } from "@erp/i18n";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

interface I18nValue {
  locale: Locale;
  setLocale: (l: Locale) => void;
  timeZone: string;
  setTimeZone: (tz: string) => void;
  t: (key: string, params?: Params) => string;
  /** Nilai dari server (non-null) menimpa pilihan lokal; tidak memicu sinkron balik ke server. */
  applyServerPrefs: (prefs: { locale?: string | null; timezone?: string | null }) => void;
  /** Daftarkan penyimpan ke server (null = lepas). Kegagalannya tidak memengaruhi penyimpanan lokal. */
  registerPrefsSync: (fn: PrefsSync | null) => void;
}

export type PrefsSync = (patch: { locale?: Locale; timezone?: string }) => Promise<unknown>;

const LOCALE_KEY = "erp.locale";
const TZ_KEY = "erp.timeZone";

const browserTimeZone = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone;

/** Zona waktu IANA valid? (Intl melempar RangeError untuk nama yang tidak dikenal.) */
export function isValidTimeZone(tz: unknown): tz is string {
  if (typeof tz !== "string" || !tz) return false;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

function readStored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* penyimpanan diblokir: preferensi hanya berlaku di sesi ini */
  }
}

const I18nContext = createContext<I18nValue>({
  locale: "id",
  setLocale: () => {},
  timeZone: "Asia/Jakarta",
  setTimeZone: () => {},
  t: (key, params) => translate(key, params, "id"),
  applyServerPrefs: () => {},
  registerPrefsSync: () => {},
});

/** Bahasa awal: pilihan tersimpan, lalu bahasa browser bila id/en, selain itu id. Dipakai juga
 * `main.tsx` untuk memuat katalognya sebelum render pertama (tanpa kilasan teks `id`). */
export function initialLocale(): Locale {
  const stored = readStored(LOCALE_KEY);
  return resolveLocale(stored ?? navigator.language.slice(0, 2));
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(initialLocale);
  // Katalog non-default dimuat lazy (#232); versi naik saat selesai agar `t` dirender ulang.
  const [catalogVersion, setCatalogVersion] = useState(0);
  useEffect(() => {
    if (isLocaleLoaded(locale)) return;
    let alive = true;
    loadLocale(locale).then(
      () => {
        if (alive) setCatalogVersion((v) => v + 1);
      },
      (err: unknown) => console.warn("Gagal memuat katalog bahasa", err),
    );
    return () => {
      alive = false;
    };
  }, [locale]);
  const [timeZone, setTimeZoneState] = useState<string>(() => {
    const stored = readStored(TZ_KEY);
    return isValidTimeZone(stored) ? stored : browserTimeZone();
  });

  const syncRef = useRef<PrefsSync | null>(null);
  // Antrian PATCH: perubahan digabung & dikirim berurutan (satu in-flight), sehingga perubahan
  // terakhir selalu menang dan respons lama tidak pernah dipakai untuk menimpa state lokal.
  const pendingRef = useRef<Parameters<PrefsSync>[0]>({});
  const flushingRef = useRef(false);
  const pushToServer = useCallback((patch: Parameters<PrefsSync>[0]) => {
    pendingRef.current = { ...pendingRef.current, ...patch };
    if (flushingRef.current) return;
    flushingRef.current = true;
    void (async () => {
      try {
        while (Object.keys(pendingRef.current).length > 0) {
          const next = pendingRef.current;
          pendingRef.current = {};
          const sync = syncRef.current;
          if (!sync) continue;
          try {
            await sync(next);
          } catch (err) {
            // Gagal (jaringan/server) → pilihan tetap tersimpan lokal; tanpa crash.
            console.warn("Gagal menyimpan preferensi ke server", err);
          }
        }
      } finally {
        flushingRef.current = false;
      }
    })();
  }, []);
  const applyServerPrefs = useCallback<I18nValue["applyServerPrefs"]>((prefs) => {
    if (prefs.locale === "id" || prefs.locale === "en") {
      writeStored(LOCALE_KEY, prefs.locale);
      setLocaleState(prefs.locale);
    }
    if (isValidTimeZone(prefs.timezone)) {
      writeStored(TZ_KEY, prefs.timezone);
      setTimeZoneState(prefs.timezone);
    }
  }, []);
  const registerPrefsSync = useCallback((fn: PrefsSync | null) => {
    syncRef.current = fn;
    if (!fn) pendingRef.current = {}; // sesi berakhir: sisa antrean bukan milik pengguna berikutnya
  }, []);

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  const value = useMemo<I18nValue>(
    () => ({
      locale,
      setLocale: (l) => {
        writeStored(LOCALE_KEY, l);
        setLocaleState(l);
        pushToServer({ locale: l });
      },
      timeZone,
      setTimeZone: (tz) => {
        const next = isValidTimeZone(tz) ? tz : browserTimeZone();
        writeStored(TZ_KEY, next);
        setTimeZoneState(next);
        pushToServer({ timezone: next });
      },
      t: (key, params) => translate(key, params, locale),
      applyServerPrefs,
      registerPrefsSync,
    }),
    // `catalogVersion`: katalog lazy selesai dimuat → `t` baru agar konsumen render ulang.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- penanda cache, bukan dibaca
    [locale, timeZone, pushToServer, applyServerPrefs, registerPrefsSync, catalogVersion],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export const useI18n = () => useContext(I18nContext);
