import { getCurrentCompanyId, shouldSendCompanyHeader } from "../company/companyStore";
import { createApiClient } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useI18n } from "../i18n-context";
import { clearPlanSignal, notePlanDenial } from "../plan/planSignal";
import { clearDrafts } from "../records/drafts";
import { useRouter } from "../router";
import { broadcastTenantSwitch, clearLastTenant, onTenantSwitched, tenantIdFromToken, writeLastTenant } from "./tenantStore";
import { dropUnownedPrefs } from "./userStorage";

type Schemas = components["schemas"];
export type AuthUser = Schemas["UserOut"];
type TokenResponse = Schemas["TokenResponse"];
type LoginBody = Schemas["LoginRequest"];
export type TenantInfo = Schemas["TenantOut"];

export type AuthStatus = "loading" | "authenticated" | "anonymous";
export type MfaInput = { code: string } | { recoveryCode: string };

export interface AuthValue {
  status: AuthStatus;
  user: AuthUser | null;
  /** Client bertipe; access token dikelola di dalamnya (memori saja). */
  api: ApiClient["client"];
  /** Ada tantangan MFA yang menunggu kode (token tantangan hanya di memori). */
  mfaPending: boolean;
  /** Sesi berakhir saat aplikasi dipakai (refresh gagal) — hanya di memori, bukan kunjungan baru/logout. */
  sessionExpired: boolean;
  /** Tenant aktif milik user (null bila daftar belum/tidak termuat). */
  tenants: TenantInfo[] | null;
  activeTenantId: string | null;
  /** Daftar tenant sudah ditentukan (sesudah login/pemulihan sesi); sebelum itu shell belum dirender. */
  tenantResolved: boolean;
  /** User punya >1 tenant dan belum memilih → arahkan ke /select-tenant. */
  tenantSelectionRequired: boolean;
  /** Tenant aktif atau pengguna berubah tanpa aksi di tab ini (mis. refresh / tab lain): tampilkan notice. */
  sessionNotice: "tenant" | "user" | null;
  dismissSessionNotice: () => void;
  /** Daftar tenant gagal dimuat (jaringan/server). */
  tenantLoadFailed: boolean;
  retryTenants: () => Promise<void>;
  /** Naik setiap ganti tenant; dipakai sebagai `key` agar state data tenant lama terbuang. */
  tenantEpoch: number;
  login: (email: string, password: string, tenantId?: string) => Promise<"ok" | "mfa" | "tenant">;
  verifyMfa: (input: MfaInput) => Promise<"ok" | "tenant">;
  /** POST switch-tenant → token baru (memori) → buang state tenant lama. Melempar bila gagal (state tak berubah). */
  switchTenant: (tenantId: string) => Promise<void>;
  cancelMfa: () => void;
  logout: () => Promise<void>;
  /** Profil sendiri berubah: pakai jawaban server tanpa memuat ulang sesi. */
  updateUser: (user: AuthUser) => void;
  loadPhoto: () => Promise<Blob>;
}

/** Satu-satunya tempat payload login dibentuk. */
export function buildLoginBody(email: string, password: string, tenantId?: string): LoginBody {
  return tenantId ? { email, password, client: "web", tenant_id: tenantId } : { email, password, client: "web" };
}

const API_PREFIX = "/api/v1";

const AuthContext = createContext<AuthValue | null>(null);

export function useAuth(): AuthValue {
  const v = useContext(AuthContext);
  if (!v) throw new Error("useAuth harus dipakai di dalam AuthProvider");
  return v;
}

/** Untuk komponen yang boleh dirender tanpa provider (mis. uji shell). */
export const useOptionalAuth = (): AuthValue | null => useContext(AuthContext);

export function AuthProvider({ children, fetchFn }: { children: ReactNode; fetchFn?: typeof fetch }) {
  const { navigate } = useRouter();
  const { locale, applyServerPrefs, registerPrefsSync } = useI18n();
  const localeRef = useRef(locale);
  localeRef.current = locale;
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [mfaToken, setMfaToken] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const hadSession = useRef(false);
  const prefsApplied = useRef(false);
  const [tenants, setTenants] = useState<TenantInfo[] | null>(null);
  const [activeTenantId, setActiveTenantId] = useState<string | null>(null);
  const [tenantResolved, setTenantResolved] = useState(false);
  const [tenantSelectionRequired, setTenantSelectionRequired] = useState(false);
  const [tenantEpoch, setTenantEpoch] = useState(0);
  const [sessionNotice, setSessionNotice] = useState<AuthValue["sessionNotice"]>(null);
  const [tenantLoadFailed, setTenantLoadFailed] = useState(false);
  const activeRef = useRef<string | null>(null);
  const tokenRef = useRef<string | null>(null);
  const userRef = useRef<string | null>(null);
  const resolveRef = useRef<((token: string) => Promise<"ok" | "tenant">) | null>(null);
  /** Naik tiap switch-tenant berhasil: refresh yang dimulai sebelumnya sudah basi. */
  const switchGen = useRef(0);
  const setActive = useCallback((id: string | null) => {
    activeRef.current = id;
    setActiveTenantId(id);
  }, []);

  const doFetch = useMemo<typeof fetch>(() => fetchFn ?? ((...a) => globalThis.fetch(...a)), [fetchFn]);
  const inflight = useRef<Promise<string | null> | null>(null);
  const sessionRef = useRef<{ refresh: () => Promise<string | null>; expire: () => void } | null>(null);
  const createClient = useCallback(
    () =>
      createApiClient({
        baseUrl: window.location.origin,
        fetch: async (req) => {
          req.headers.set("Accept-Language", localeRef.current);
          // Company aktif; pemanggil yang sudah mengirim header eksplisit tidak ditimpa.
          const cid = getCurrentCompanyId();
          if (cid && !req.headers.has("X-Company-Id") && shouldSendCompanyHeader(req.url)) req.headers.set("X-Company-Id", cid);
          const res = await doFetch(req);
          void notePlanDenial(req, res);
          return res;
        },
        refresh: async () => sessionRef.current?.refresh(),
        onAuthFailure: () => sessionRef.current?.expire(),
      }),
    [doFetch],
  );
  const [api, setApi] = useState<ApiClient>(createClient);
  const apiRef = useRef(api);
  /** Pengguna atau tenant berganti: langkah yang masih berjalan di client lama ditolak, bukan memakai sesi baru. */
  const renewClient = useCallback(() => {
    apiRef.current.close();
    apiRef.current = createClient();
    setApi(apiRef.current);
  }, [createClient]);

  const clear = useCallback(() => {
    if (userRef.current) renewClient();
    clearPlanSignal();
    tokenRef.current = null;
    activeRef.current = null;
    userRef.current = null;
    setTenantLoadFailed(false);
    setSessionNotice(null);
    prefsApplied.current = false;
    setUser(null);
    setMfaToken(null);
    setTenants(null);
    setActiveTenantId(null);
    setTenantResolved(false);
    setTenantSelectionRequired(false);
    setStatus("anonymous");
  }, [renewClient]);

  /** Refresh gagal: tandai "sesi berakhir" hanya bila sebelumnya ada sesi aktif. */
  const expire = useCallback(() => {
    setSessionExpired(hadSession.current);
    hadSession.current = false;
    clear();
  }, [clear]);

  /** Pasang sesi baru; `true` bila penggunanya berbeda dari yang sedang tampil, dan semua state miliknya sudah dibuang. */
  const accept = useCallback((data: TokenResponse): boolean => {
    const changed = userRef.current !== null && userRef.current !== data.user.id;
    if (changed) {
      clear();
      setTenantEpoch((e) => e + 1);
    }
    const tid = tenantIdFromToken(data.access_token);
    if (tid) {
      const prev = activeRef.current;
      setActive(tid);
      if (prev && prev !== tid) {
        renewClient();
        // Tenant berubah di luar aksi user ini (refresh/tab lain): buang state lama, kembali ke beranda.
        clearPlanSignal();
        setTenantEpoch((e) => e + 1);
        setSessionNotice("tenant");
        navigate("/", { replace: true });
      }
    }
    apiRef.current.setAccessToken(data.access_token);
    tokenRef.current = data.access_token;
    setUser(data.user);
    userRef.current = data.user.id;
    clearDrafts(data.user.id); // pengguna lain di tab yang sama tidak mewarisi isian form
    dropUnownedPrefs();
    // Preferensi tersimpan di server (login & pemulihan sesi) menimpa localStorage.
    // Hanya sekali per sesi: refresh token berkala tidak boleh menimpa pilihan lokal yang gagal tersinkron.
    if (!prefsApplied.current) {
      prefsApplied.current = true;
      applyServerPrefs({ locale: data.user.locale, timezone: data.user.timezone });
    }
    setMfaToken(null);
    setSessionExpired(false);
    hadSession.current = true;
    setStatus("authenticated");
    return changed;
  }, [clear, setActive, navigate, applyServerPrefs, renewClient]);

  /** Tukar cookie refresh (HttpOnly) dengan access token; single-flight (aman untuk StrictMode). */
  const refreshSession = useCallback((): Promise<string | null> => {
    inflight.current ??= (async () => {
      const gen = switchGen.current;
      const owner = userRef.current;
      try {
        const res = await doFetch(`${API_PREFIX}/auth/refresh`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "X-CSRF-Protection": "1", "Accept-Language": localeRef.current },
        });
        const data = res.ok ? ((await res.json()) as TokenResponse) : null;
        if (userRef.current !== owner) return tokenRef.current; // keluar atau masuk selagi refresh berjalan
        if (!data) return null;
        // Switch selesai selagi refresh berjalan: hasilnya (tenant lama) dibuang, pakai token terbaru.
        if (gen !== switchGen.current && tokenRef.current) return tokenRef.current;
        if (accept(data)) {
          // Orang lain masuk lewat tab lain: halaman yang terbuka milik pengguna sebelumnya, jadi mulai lagi dari beranda.
          navigate("/", { replace: true });
          setSessionNotice("user");
          void resolveRef.current?.(data.access_token);
        }
        return data.access_token;
      } catch {
        return userRef.current !== owner ? tokenRef.current : null;
      } finally {
        inflight.current = null;
      }
    })();
    return inflight.current;
  }, [doFetch, accept, navigate]);

  // Layout effect: siap sebelum effect mana pun di halaman memanggil API.
  useLayoutEffect(() => {
    sessionRef.current = { refresh: refreshSession, expire };
  }, [refreshSession, expire]);

  // Perubahan bahasa/zona waktu oleh user disimpan ke server selama sesi aktif.
  useEffect(() => {
    if (status !== "authenticated") return;
    registerPrefsSync(async (patch) => {
      const { error } = await api.client.PATCH("/api/v1/auth/me", { body: patch });
      if (error) throw new Error("PATCH /auth/me gagal");
    });
    return () => registerPrefsSync(null);
  }, [status, api, registerPrefsSync]);

  /** Tukar tenant aktif sesi; token baru hanya di memori. */
  const applySwitch = useCallback(
    async (used: ApiClient, tenantId: string) => {
      const { data } = await used.client.POST("/api/v1/auth/switch-tenant", { body: { tenant_id: tenantId } });
      if (!data) throw new Error("empty switch response");
      if (apiRef.current !== used) throw new Error("session changed");
      used.setAccessToken(data.access_token);
      tokenRef.current = data.access_token;
      switchGen.current += 1;
    },
    [],
  );

  /** Tentukan tenant aktif sesudah sesi terbentuk: 1 tenant → otomatis; >1 tanpa pilihan → minta pilih. */
  const resolveTenants = useCallback(
    async (token: string): Promise<"ok" | "tenant"> => {
      let list: TenantInfo[];
      const used = apiRef.current;
      const owner = userRef.current;
      // Client diganti selagi memuat: tenant berganti di tab lain → ulangi; keluar/berganti pengguna → bukan urusan panggilan ini.
      const moved = () => apiRef.current !== used;
      const restart = async () => (owner && owner === userRef.current && resolveRef.current ? resolveRef.current(tokenRef.current!) : "ok");
      try {
        const { data } = await used.client.GET("/api/v1/auth/tenants");
        if (!data) throw new Error("empty tenants response");
        list = data;
      } catch {
        if (moved()) return restart();
        // Gagal memuat: jangan tampilkan shell tanpa tenant; user bisa mencoba lagi.
        setTenantLoadFailed(true);
        return "ok";
      }
      if (moved()) return restart();
      setTenantLoadFailed(false);
      let active = tenantIdFromToken(token);
      let needs = false;
      if (!(active && list.some((x) => x.tenant_id === active))) {
        active = null;
        if (list.length === 1) {
          try {
            await applySwitch(used, list[0]!.tenant_id);
            active = list[0]!.tenant_id;
            if (owner) writeLastTenant(owner, active);
          } catch {
            needs = true;
          }
        } else if (list.length > 1) needs = true;
        if (moved()) return restart();
      }
      setTenants(list);
      setActive(active);
      setTenantSelectionRequired(needs);
      setTenantResolved(true);
      return needs ? "tenant" : "ok";
    },
    [applySwitch, setActive],
  );

  useEffect(() => {
    resolveRef.current = resolveTenants;
  }, [resolveTenants]);

  const retryTenants = useCallback(async () => {
    setTenantLoadFailed(false);
    if (tokenRef.current) await resolveTenants(tokenRef.current);
  }, [resolveTenants]);

  // Pulihkan sesi dari cookie refresh saat aplikasi dibuka.
  useEffect(() => {
    void refreshSession().then(async (token) => {
      if (!token) clear();
      else await resolveTenants(token);
    });
  }, [refreshSession, clear, resolveTenants]);

  const login = useCallback(
    async (email: string, password: string, tenantId?: string) => {
      const { data } = await api.client.POST("/api/v1/auth/login", { body: buildLoginBody(email, password, tenantId) });
      if (data && "mfa_token" in data) {
        setMfaToken(data.mfa_token);
        return "mfa" as const;
      }
      if (!data) throw new Error("empty login response");
      accept(data);
      return resolveTenants(data.access_token);
    },
    [api, accept, resolveTenants],
  );

  const verifyMfa = useCallback(
    async (input: MfaInput) => {
      if (!mfaToken) throw new Error("no pending MFA challenge");
      const body =
        "code" in input
          ? { mfa_token: mfaToken, code: input.code }
          : { mfa_token: mfaToken, recovery_code: input.recoveryCode };
      const { data } = await api.client.POST("/api/v1/auth/mfa/verify", { body });
      if (!data) throw new Error("empty verify response");
      accept(data);
      return resolveTenants(data.access_token);
    },
    [api, accept, mfaToken, resolveTenants],
  );

  const switchTenant = useCallback(
    async (tenantId: string) => {
      if (apiRef.current !== api) throw new Error("session changed"); // langkah lanjutan dari sesi sebelumnya
      await applySwitch(api, tenantId);
      renewClient();
      apiRef.current.setAccessToken(tokenRef.current);
      if (userRef.current) writeLastTenant(userRef.current, tenantId);
      setActive(tenantId);
      setTenantSelectionRequired(false);
      setSessionNotice((n) => (n === "user" ? n : null)); // pengguna baru yang masih harus memilih tenant tetap diberi tahu
      clearPlanSignal();
      setTenantEpoch((e) => e + 1);
      broadcastTenantSwitch(tenantId);
    },
    [api, applySwitch, setActive, renewClient],
  );

  // Tab lain berganti tenant: sesi (cookie) ikut berganti → refresh, lalu `accept` me-remount bila tid beda.
  useEffect(() => {
    if (status !== "authenticated") return;
    return onTenantSwitched(() => {
      void refreshSession();
    });
  }, [status, refreshSession]);

  const logout = useCallback(async () => {
    const owner = userRef.current;
    clearDrafts(); // tidak menunggu jaringan; diulang di bawah untuk isian yang diketik selagi menunggu
    try {
      await api.client.POST("/api/v1/auth/logout");
    } catch {
      /* token lokal tetap dibuang walau server gagal dihubungi */
    }
    navigate("/login", { replace: true });
    hadSession.current = false;
    setSessionExpired(false);
    if (owner) clearLastTenant(owner);
    clearDrafts();
    clear();
  }, [api, navigate, clear]);

  const value = useMemo<AuthValue>(
    () => ({
      status,
      user,
      api: api.client,
      mfaPending: mfaToken !== null,
      sessionExpired,
      tenants,
      activeTenantId,
      tenantResolved,
      tenantSelectionRequired,
      tenantEpoch,
      sessionNotice,
      dismissSessionNotice: () => setSessionNotice(null),
      tenantLoadFailed,
      retryTenants,
      login,
      verifyMfa,
      switchTenant,
      cancelMfa: () => setMfaToken(null),
      logout,
      updateUser: setUser,
      loadPhoto: async () => (await api.client.GET("/api/v1/auth/me/photo", { parseAs: "blob" })).data as Blob,
    }),
    [status, user, api, mfaToken, sessionExpired, tenants, activeTenantId, tenantResolved, tenantSelectionRequired, tenantEpoch, sessionNotice, tenantLoadFailed, retryTenants, login, verifyMfa, switchTenant, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
