/** Presisi mata uang ISO 4217 (subset umum). Sumber backend: app/core/money.py. */
export const CURRENCY_DECIMALS: Readonly<Record<string, number>> = {
  IDR: 0, USD: 2, EUR: 2, SGD: 2, JPY: 0, MYR: 2, CNY: 2,
  GBP: 2, AUD: 2, HKD: 2, THB: 2, KRW: 0, INR: 2, VND: 0, PHP: 2, SAR: 2, AED: 2, CHF: 2, NZD: 2, CAD: 2, BHD: 3, KWD: 3,
};

export function currencyDecimals(code: string): number {
  const d = CURRENCY_DECIMALS[code.toUpperCase()];
  if (d === undefined) throw new Error(`Unknown currency: ${code}`);
  return d;
}

/**
 * Bulatkan nilai desimal (string) ke presisi mata uang, ROUND_HALF_UP (menjauh dari nol),
 * tanpa float. Mengembalikan string desimal kanonik, mis. "1234.50".
 */
export function roundMoney(value: string, currency: string): string {
  const dec = currencyDecimals(currency);
  const m = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!m) throw new Error(`Invalid decimal: ${value}`);
  const neg = m[1] === "-";
  const frac = m[3] ?? "";
  const padded = frac.padEnd(dec + 1, "0");
  let scaled = BigInt(m[2] + padded.slice(0, dec));
  if (padded.charCodeAt(dec) >= 53) scaled += 1n; // digit berikutnya >= 5
  const s = scaled.toString().padStart(dec + 1, "0");
  const out = dec ? `${s.slice(0, -dec)}.${s.slice(-dec)}` : s;
  return neg && scaled !== 0n ? `-${out}` : out;
}
