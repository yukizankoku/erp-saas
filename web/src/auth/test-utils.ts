import { vi } from "vitest";

export const TOKEN = {
  access_token: "access-1",
  token_type: "bearer",
  expires_in: 900,
  user: { id: "11111111-1111-1111-1111-111111111111", email: "a@example.com", full_name: "Ani Tester" },
};

export const jsonResponse = (status: number, body?: unknown, type = "application/json") =>
  new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "content-type": type } });

export const problem = (status: number, code: string) => jsonResponse(status, { code, title: code }, "application/problem+json");

export const CHOICES = "GET /api/v1/org/companies/choices";
type Handler = (req: Request) => Response | Promise<Response>;

/** fetch palsu: kunci "METHOD /path"; tidak ada jaringan. `calls` mencatat request (body sudah dibaca). */
export function mockApi(handlers: Record<string, Handler>) {
  const calls: { key: string; body: unknown; auth: string | null; lang: string | null; ifMatch: string | null; search: string }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init);
    const key = `${req.method} ${new URL(req.url).pathname}`;
    const text = await req.clone().text();
    calls.push({ key, body: !text ? null : req.headers.get("content-type")?.includes("json") ? JSON.parse(text) : text, auth: req.headers.get("authorization"), lang: req.headers.get("accept-language"), ifMatch: req.headers.get("if-match"), search: new URL(req.url).search });
    // Pemilih perusahaan memakai data yang sama dengan daftar perusahaan, kecuali test mengaturnya sendiri.
    const h = handlers[key] ?? (key === CHOICES ? handlers["GET /api/v1/org/companies"] : undefined) ?? (key === "GET /api/v1/auth/tenants" ? () => jsonResponse(200, []) : undefined)
      ?? (key === "GET /api/v1/views" ? () => jsonResponse(200, { items: [] }) : undefined);
    return h ? h(req) : jsonResponse(404, { code: "not_found" }, "application/problem+json");
  });
  return Object.assign(fn as unknown as typeof fetch, { calls });
}
