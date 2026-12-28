/** Problem Details (RFC 9457) → `ApiError` dengan kunci i18n (`errors.<code>`). */

export interface FieldError {
  /** Lokasi field, mis. ["body", "email"]. */
  loc: string[];
  msg: string;
  /** Jenis galat: `type` (validasi) atau `code` (temuan per item, mis. `iam.role_in_use`). */
  type: string;
}

export const GENERIC_ERROR_KEY = "errors.generic";

export class ApiError extends Error {
  readonly status: number;
  /** Kode stabil backend (mis. `record.conflict`); `null` bila respons bukan problem+json berkode. */
  readonly code: string | null;
  readonly title: string | null;
  readonly detail: string | null;
  readonly fieldErrors: FieldError[];
  /** Data terstruktur per kode galat (mis. `plan.limit_exceeded`: key, limit, current). */
  readonly details: Record<string, unknown> | null;
  /** Detik, dari header `Retry-After` (429/503). */
  readonly retryAfter: number | null;

  constructor(init: {
    status: number;
    code?: string | null;
    title?: string | null;
    detail?: string | null;
    fieldErrors?: FieldError[];
    details?: Record<string, unknown> | null;
    retryAfter?: number | null;
  }) {
    super(init.detail ?? init.title ?? `HTTP ${init.status}`);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code ?? null;
    this.title = init.title ?? null;
    this.detail = init.detail ?? null;
    this.fieldErrors = init.fieldErrors ?? [];
    this.details = init.details ?? null;
    this.retryAfter = init.retryAfter ?? null;
  }

  /** Kunci katalog i18n; selalu ada (fallback generik). */
  get i18nKey(): string {
    return this.code ? `errors.${this.code}` : GENERIC_ERROR_KEY;
  }
}

const str = (v: unknown): string | null => (typeof v === "string" ? v : null);

function parseFieldErrors(v: unknown): FieldError[] {
  if (!Array.isArray(v)) return [];
  return v.flatMap((e) => {
    if (typeof e !== "object" || e === null) return [];
    const r = e as Record<string, unknown>;
    return [
      {
        loc: Array.isArray(r.loc) ? r.loc.map(String) : [],
        msg: str(r.msg) ?? "",
        type: str(r.type) ?? str(r.code) ?? "",
      },
    ];
  });
}

/** Ubah respons non-2xx menjadi `ApiError`. Tidak pernah melempar; body non-JSON → fallback. */
export async function parseProblem(response: Response): Promise<ApiError> {
  const retryRaw = Number(response.headers.get("retry-after"));
  const retryAfter = Number.isFinite(retryRaw) && retryRaw > 0 ? retryRaw : null;
  let body: unknown = null;
  const type = response.headers.get("content-type") ?? "";
  if (/json/i.test(type)) {
    try {
      body = await response.json();
    } catch {
      body = null;
    }
  }
  const r = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
  return new ApiError({
    status: response.status,
    code: str(r.code),
    title: str(r.title),
    detail: str(r.detail),
    fieldErrors: parseFieldErrors(r.errors),
    details: typeof r.details === "object" && r.details !== null && !Array.isArray(r.details) ? (r.details as Record<string, unknown>) : null,
    retryAfter,
  });
}
