import createOpenApiClient from "openapi-fetch";
import type { paths } from "./schema";
import { ApiError, parseProblem } from "./problem";

export interface ApiClientOptions {
  /** Mis. "/api/v1" atau "https://api.example.com". */
  baseUrl: string;
  /**
   * Menukar sesi dengan access token baru (mis. POST /auth/refresh); lempar error atau
   * kembalikan null/"" bila gagal. Dipanggil single-flight.
   */
  refresh?: () => Promise<string | null | undefined>;
  /** Dipanggil sekali per kegagalan refresh: aplikasi kembali ke halaman login. */
  onAuthFailure?: () => void;
  /** Path (relatif ke baseUrl) yang tidak memicu refresh pada 401, mis. login & refresh. */
  noRefreshPaths?: string[];
  /** Pengganti fetch (uji). Menerima `Request` utuh. */
  fetch?: (request: Request) => Promise<Response>;
}

const DEFAULT_NO_REFRESH = ["/auth/login", "/auth/refresh", "/auth/mfa/verify"];

/**
 * Client bertipe. Access token hanya di memori (closure), tidak pernah di localStorage.
 * Respons non-2xx dilempar sebagai `ApiError`.
 */
export function createApiClient(options: ApiClientOptions) {
  const baseFetch = options.fetch ?? ((r) => globalThis.fetch(r));
  const noRefresh = options.noRefreshPaths ?? DEFAULT_NO_REFRESH;
  let accessToken: string | null = null;
  let inflight: Promise<string | null> | null = null;
  let closed = false;
  const ended = () => new ApiError({ status: 401, code: "auth.session_changed" });

  const refreshOnce = (): Promise<string | null> => {
    inflight ??= (async () => {
      try {
        const token = (await options.refresh?.()) || null;
        if (!token) throw new Error("refresh failed");
        accessToken = token;
        return token;
      } catch {
        accessToken = null;
        if (!closed) options.onAuthFailure?.();
        return null;
      } finally {
        inflight = null;
      }
    })();
    return inflight;
  };

  const withAuth = (req: Request, token: string | null): Request => {
    if (token) req.headers.set("Authorization", `Bearer ${token}`);
    return req;
  };

  const authFetch = async (input: Request): Promise<Response> => {
    if (closed) throw ended();
    const retryCopy = input.clone();
    const first = await baseFetch(withAuth(input, accessToken));
    const path = new URL(input.url, "http://x").pathname;
    const skip = !options.refresh || noRefresh.some((p) => path.endsWith(p));
    if (first.status === 401 && !skip) {
      if (closed) throw ended();
      const token = await refreshOnce();
      if (token) {
        if (closed) throw ended(); // cookie sesi ternyata milik pengguna/tenant lain (tab lain)
        // Satu kali ulang saja; 401 kedua diteruskan sebagai error (tanpa loop).
        const second = await baseFetch(withAuth(retryCopy, token));
        if (!second.ok) throw await parseProblem(second);
        return second;
      }
    }
    if (!first.ok) throw await parseProblem(first);
    return first;
  };

  const client = createOpenApiClient<paths>({ baseUrl: options.baseUrl, fetch: authFetch });

  return {
    client,
    setAccessToken(token: string | null) {
      accessToken = token;
    },
    getAccessToken: () => accessToken,
    /**
     * Akhiri client ini: satu client = satu pengguna di satu tenant. Sesudahnya semua permintaan ditolak
     * `auth.session_changed`, termasuk langkah lanjutan yang masih berjalan, sehingga tidak ada yang terkirim
     * memakai sesi berikutnya.
     */
    close() {
      closed = true;
      accessToken = null;
    },
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;
