import type { ApiClient, components } from "@erp/api-client";

export type Currency = components["schemas"]["CurrencyRead"];
export type Rate = components["schemas"]["RateRead"];
export type RatePage = components["schemas"]["RatePage"];
export type RateType = "transaction" | "tax";

export interface RateFilter {
  from?: string;
  to?: string;
  rateType?: RateType | "";
  dateFrom?: string;
  dateTo?: string;
  page?: number;
  pageSize?: number;
}

/** Kurs: string desimal ≤10 digit bulat & ≤10 desimal (sama dengan backend), harus > 0. Tanpa konversi ke Number. */
export const RATE_PATTERN = /^[0-9]{1,10}(\.[0-9]{1,10})?$/;
export const isPositiveRate = (v: string): boolean => RATE_PATTERN.test(v) && /[1-9]/.test(v);

/** Klien tipis `/api/v1/currency`; non-2xx dilempar sebagai `ApiError`. Kurs selalu string. */
export function createCurrencyApi(client: ApiClient["client"]) {
  return {
    async currencies(): Promise<Currency[]> {
      const { data } = await client.GET("/api/v1/currency/currencies", {});
      return data ?? [];
    },
    async rates(f: RateFilter = {}): Promise<RatePage> {
      const pageSize = f.pageSize ?? 50;
      const { data } = await client.GET("/api/v1/currency/rates", {
        params: {
          query: {
            from: f.from || undefined,
            to: f.to || undefined,
            rate_type: f.rateType || undefined,
            date_from: f.dateFrom || undefined,
            date_to: f.dateTo || undefined,
            page: f.page ?? 1,
            page_size: pageSize,
          },
        },
      });
      return data ?? { items: [], page: 1, page_size: pageSize, has_more: false };
    },
    async setRate(body: { from_currency: string; to_currency: string; rate_date: string; rate: string; rate_type: RateType }): Promise<void> {
      await client.PUT("/api/v1/currency/rates", { body: { ...body, source: "manual" } });
    },
  };
}
export type CurrencyApi = ReturnType<typeof createCurrencyApi>;
