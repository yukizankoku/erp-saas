import { createApiClient } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useI18n } from "../i18n-context";
import { useRouter } from "../router";

type Schemas = components["schemas"];
export type AuthUser = Schemas["UserOut"];
type TokenResponse = Schemas["TokenResponse"];
type LoginBody = Schemas["LoginRequest"];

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
  login: (email: string, password: string) => Promise<"ok" | "mfa">;
  verifyMfa: (input: MfaInput) => Promise<void>;
  cancelMfa: () => void;
  logout: () => Promise<void>;
}

/** Satu-satunya tempat payload login dibentuk. */
// TODO(#74): tambahkan `tenant_id` + pemilih tenant saat PR #74 (tenant di login) di-merge.
export function buildLoginBody(email: string, password: string): LoginBody {
  return { email, password, client: "web" };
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
  const { locale } = useI18n();
  const localeRef = useRef(locale);
  localeRef.current = locale;
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [mfaToken, setMfaToken] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const hadSession = useRef(false);

  const doFetch = useMemo<typeof fetch>(() => fetchFn ?? ((...a) => globalThis.fetch(...a)), [fetchFn]);
  const inflight = useRef<Promise<string | null> | null>(null);
  const apiRef = useRef<ApiClient | null>(null);

  const clear = useCallback(() => {
    apiRef.current?.setAccessToken(null);
    setUser(null);
    setMfaToken(null);
    setStatus("anonymous");
  }, []);

  /** Refresh gagal: tandai "sesi berakhir" hanya bila sebelumnya ada sesi aktif. */
  const expire = useCallback(() => {
    setSessionExpired(hadSession.current);
    hadSession.current = false;
    clear();
  }, [clear]);

  const accept = useCallback((data: TokenResponse) => {
    apiRef.current?.setAccessToken(data.access_token);
    setUser(data.user);
    setMfaToken(null);
    setSessionExpired(false);
    hadSession.current = true;
    setStatus("authenticated");
  }, []);

  /** Tukar cookie refresh (HttpOnly) dengan access token; single-flight (aman untuk StrictMode). */
  const refreshSession = useCallback((): Promise<string | null> => {
    inflight.current ??= (async () => {
      try {
        const res = await doFetch(`${API_PREFIX}/auth/refresh`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "X-CSRF-Protection": "1", "Accept-Language": localeRef.current },
        });
        if (!res.ok) return null;
        const data = (await res.json()) as TokenResponse;
        accept(data);
        return data.access_token;
      } catch {
        return null;
      } finally {
        inflight.current = null;
      }
    })();
    return inflight.current;
  }, [doFetch, accept]);

  if (apiRef.current === null) {
    apiRef.current = createApiClient({
      baseUrl: window.location.origin,
      fetch: (req) => {
        req.headers.set("Accept-Language", localeRef.current);
        return doFetch(req);
      },
      refresh: () => refreshSession(),
      onAuthFailure: () => expire(),
    });
  }
  const api = apiRef.current;

  // Pulihkan sesi dari cookie refresh saat aplikasi dibuka.
  useEffect(() => {
    void refreshSession().then((token) => {
      if (!token) clear();
    });
  }, [refreshSession, clear]);

  const login = useCallback(
    async (email: string, password: string) => {
      const { data } = await api.client.POST("/api/v1/auth/login", { body: buildLoginBody(email, password) });
      if (data && "mfa_token" in data) {
        setMfaToken(data.mfa_token);
        return "mfa" as const;
      }
      if (!data) throw new Error("empty login response");
      accept(data);
      return "ok" as const;
    },
    [api, accept],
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
    },
    [api, accept, mfaToken],
  );

  const logout = useCallback(async () => {
    try {
      await api.client.POST("/api/v1/auth/logout");
    } catch {
      /* token lokal tetap dibuang walau server gagal dihubungi */
    }
    navigate("/login", { replace: true });
    hadSession.current = false;
    setSessionExpired(false);
    clear();
  }, [api, navigate, clear]);

  const value = useMemo<AuthValue>(
    () => ({
      status,
      user,
      api: api.client,
      mfaPending: mfaToken !== null,
      sessionExpired,
      login,
      verifyMfa,
      cancelMfa: () => setMfaToken(null),
      logout,
    }),
    [status, user, api, mfaToken, sessionExpired, login, verifyMfa, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
