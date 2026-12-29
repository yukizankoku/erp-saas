// Header keamanan web (PRD §Keamanan, #291). `headers` di vercel.json harus persis sama dengan
// daftar di bawah, dan HTML hasil build tidak boleh berisi skrip/gaya inline yang diblokir CSP.
// Mengubah header berarti mengubah dua tempat dengan sengaja; perbandingan longgar mudah lolos.
// PWA yang sudah terpasang baru memakai header baru setelah isi index.html berubah.
// Pemakaian: node scripts/check-web-headers.mjs <folder dist>
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

const PAGE_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' blob:", // pratinjau gambar lampiran (#319)
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");
const API_CSP = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

const rule = (source, headers) => ({
  source,
  headers: Object.entries(headers).map(([key, value]) => ({ key, value })),
});
export const EXPECTED = [
  rule("/(.*)", {
    "Strict-Transport-Security": "max-age=63072000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin",
  }),
  rule("/api/(.*)", { "Content-Security-Policy": API_CSP }),
  rule("/((?!api/).*)", { "Content-Security-Policy": PAGE_CSP }),
];

export function headerProblems(config) {
  return isDeepStrictEqual(config.headers, EXPECTED)
    ? []
    : [`"headers" di vercel.json berbeda dari yang diharapkan:\n${JSON.stringify(EXPECTED, null, 2)}`];
}

export function inlineProblems(name, html) {
  const problems = [];
  for (const [, attrs, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script/gi)) {
    if (!/\bsrc=/.test(attrs) || body.trim()) problems.push(`${name}: skrip inline`);
  }
  if (/<style\b/i.test(html)) problems.push(`${name}: <style> inline`);
  if (/<[^>]+\s(on\w+|style)\s*=/i.test(html)) problems.push(`${name}: atribut on*/style inline`);
  return problems;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const dist = process.argv[2] ?? "dist";
  const vercel = join(dirname(fileURLToPath(import.meta.url)), "..", "vercel.json");
  const pages = readdirSync(dist).filter((f) => f.endsWith(".html"));
  const problems = [
    ...headerProblems(JSON.parse(readFileSync(vercel, "utf8"))),
    ...(pages.length ? [] : [`${dist}: tidak ada halaman HTML`]),
    ...pages.flatMap((f) => inlineProblems(f, readFileSync(join(dist, f), "utf8"))),
  ];
  if (problems.length) {
    console.error(`Header keamanan web gagal:\n- ${problems.join("\n- ")}`);
    process.exit(1);
  }
  console.log(`Header keamanan web lengkap; ${pages.length} halaman tanpa skrip/gaya inline`);
}
