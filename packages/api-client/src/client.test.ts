import { describe, expect, it, vi } from "vitest";
import { ApiError, createApiClient, parseProblem } from "./index";

const json = (status: number, body: unknown, type = "application/json") =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": type } });

describe("refresh otomatis", () => {
  it("request paralel yang 401 hanya memicu satu refresh, lalu diulang dengan token baru", async () => {
    const seen: string[] = [];
    const fetchMock = vi.fn(async (req: Request) => {
      const auth = req.headers.get("authorization") ?? "";
      seen.push(auth);
      return auth === "Bearer new" ? json(200, { status: "ok" }) : json(401, { code: "auth.unauthenticated" }, "application/problem+json");
    });
    let refreshes = 0;
    const api = createApiClient({
      baseUrl: "http://t/api/v1",
      fetch: fetchMock,
      refresh: async () => {
        refreshes++;
        await new Promise((r) => setTimeout(r, 5));
        return "new";
      },
    });
    api.setAccessToken("old");
    const results = await Promise.all([
      api.client.GET("/api/v1/health"),
      api.client.GET("/api/v1/health"),
      api.client.GET("/api/v1/health"),
    ]);
    expect(refreshes).toBe(1);
    expect(results.every((r) => r.response.status === 200)).toBe(true);
    expect(api.getAccessToken()).toBe("new");
    expect(seen.filter((a) => a === "Bearer old")).toHaveLength(3);
  });

  it("refresh gagal → onAuthFailure sekali dan ApiError 401 dilempar", async () => {
    const onAuthFailure = vi.fn();
    const fetchMock = vi.fn(async () => json(401, { code: "auth.unauthenticated" }, "application/problem+json"));
    const api = createApiClient({
      baseUrl: "http://t/api/v1",
      fetch: fetchMock,
      refresh: async () => {
        throw new Error("nope");
      },
      onAuthFailure,
    });
    api.setAccessToken("old");
    const [a, b] = await Promise.allSettled([api.client.GET("/api/v1/health"), api.client.GET("/api/v1/health")]);
    expect(a.status).toBe("rejected");
    expect(b.status).toBe("rejected");
    expect((a as PromiseRejectedResult).reason).toBeInstanceOf(ApiError);
    expect(onAuthFailure).toHaveBeenCalledTimes(1);
    expect(api.getAccessToken()).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(2); // tanpa retry setelah refresh gagal
  });

  it("401 setelah refresh berhasil tidak diulang tanpa batas", async () => {
    const fetchMock = vi.fn(async () => json(401, {}, "application/problem+json"));
    const refresh = vi.fn(async () => "new");
    const api = createApiClient({ baseUrl: "http://t/api/v1", fetch: fetchMock, refresh });
    await expect(api.client.GET("/api/v1/health")).rejects.toBeInstanceOf(ApiError);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  describe("close(): sesi berganti", () => {
    const session = (fetch: (req: Request) => Response | Promise<Response>, refresh = async (): Promise<string | null> => "baru") => {
      const sent: string[] = [];
      const onAuthFailure = vi.fn();
      const api = createApiClient({
        baseUrl: "http://t/api/v1", refresh, onAuthFailure,
        fetch: async (req) => { sent.push(`${req.method} ${req.headers.get("authorization")}`); return fetch(req); },
      });
      api.setAccessToken("lama");
      return { api, sent, onAuthFailure };
    };
    const expired = () => json(401, { code: "auth.unauthenticated" }, "application/problem+json");
    const change = (api: ReturnType<typeof createApiClient>) => api.client.PATCH("/api/v1/auth/me", { body: {} as never });
    const code = "auth.session_changed";

    it("sesudahnya semua permintaan ditolak tanpa dikirim, walau token dipasang lagi", async () => {
      const { api, sent } = session(() => json(200, {}));
      api.close();
      api.setAccessToken("milik orang lain");
      await expect(change(api)).rejects.toMatchObject({ code });
      await expect(api.client.GET("/api/v1/health")).rejects.toMatchObject({ code });
      expect(sent).toEqual([]);
    });

    it("ditutup selagi refresh: permintaan tidak diulang dengan token baru", async () => {
      const { api, sent } = session(expired, async () => { api.close(); return "milik orang lain"; });
      await expect(change(api)).rejects.toMatchObject({ code });
      expect(sent).toEqual(["PATCH Bearer lama"]);
    });

    it("ditutup selagi permintaan berjalan: 401 tidak memicu refresh atau mengakhiri sesi yang baru", async () => {
      const refresh = vi.fn(async () => null);
      const { api, onAuthFailure } = session(() => { api.close(); return expired(); }, refresh);
      await expect(change(api)).rejects.toMatchObject({ code });
      expect(refresh).not.toHaveBeenCalled();
      expect(onAuthFailure).not.toHaveBeenCalled();
    });

    it("refresh yang gagal setelah ditutup tidak mengakhiri sesi yang baru", async () => {
      const { api, onAuthFailure } = session(expired, async () => { api.close(); return null; });
      await expect(change(api)).rejects.toMatchObject({ status: 401 });
      expect(onAuthFailure).not.toHaveBeenCalled();
    });
  });

  it("401 pada endpoint login tidak memicu refresh", async () => {
    const refresh = vi.fn(async () => "new");
    const fetchMock = vi.fn(async () => json(401, { code: "auth.invalid_credentials" }, "application/problem+json"));
    const api = createApiClient({ baseUrl: "http://t/api/v1", fetch: fetchMock, refresh });
    await expect(
      api.client.POST("/api/v1/auth/login", { body: { email: "a@b.c", password: "x" } as never }),
    ).rejects.toMatchObject({ code: "auth.invalid_credentials" });
    expect(refresh).not.toHaveBeenCalled();
  });
});

describe("parseProblem", () => {
  it("membaca problem+json dengan code, field errors, Retry-After", async () => {
    const res = new Response(
      JSON.stringify({
        type: "about:blank",
        title: "Permintaan tidak valid",
        status: 422,
        detail: "Periksa isian.",
        code: "request.invalid",
        errors: [{ type: "missing", loc: ["body", "email"], msg: "Field required" }],
      }),
      { status: 422, headers: { "content-type": "application/problem+json", "retry-after": "7" } },
    );
    const err = await parseProblem(res);
    expect(err.status).toBe(422);
    expect(err.code).toBe("request.invalid");
    expect(err.i18nKey).toBe("errors.request.invalid");
    expect(err.fieldErrors).toEqual([{ type: "missing", loc: ["body", "email"], msg: "Field required" }]);
    expect(err.retryAfter).toBe(7);
  });

  it("body non-JSON / JSON rusak → fallback generik", async () => {
    const html = await parseProblem(new Response("<h1>502</h1>", { status: 502, headers: { "content-type": "text/html" } }));
    expect(html.status).toBe(502);
    expect(html.code).toBeNull();
    expect(html.i18nKey).toBe("errors.generic");
    const broken = await parseProblem(new Response("{oops", { status: 500, headers: { "content-type": "application/problem+json" } }));
    expect(broken.i18nKey).toBe("errors.generic");
  });
});
