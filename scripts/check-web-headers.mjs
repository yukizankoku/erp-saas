// Header keamanan web (PRD §Keamanan, #291): vercel.json harus tetap mengirimnya untuk semua
// halaman, dan hasil build tidak boleh berisi skrip/gaya inline yang akan diblokir CSP.
// Pemakaian: node scripts/check-web-headers.mjs <folder dist>
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const PAGES = ["/", "/login", "/accept-invite", "/assets/index-abc.js", "/sw.js"];
const API = "/api/v1/auth/me";

export function headersFor(config, path) {
  const found = {};
  for (const rule of config.headers ?? []) {
    if (new RegExp(`^${rule.source}$`).test(path)) {
      for (const { key, value } of rule.headers) found[key.toLowerCase()] = value;
    }
  }
  return found;
}

export function headerProblems(config) {
  const problems = [];
  const need = (ok, message) => ok || problems.push(message);
  for (const path of [...PAGES, API]) {
    const h = headersFor(config, path);
    const age = Number(/max-age=(\d+)/.exec(h["strict-transport-security"] ?? "")?.[1] ?? 0);
    need(age >= 31536000, `${path}: Strict-Transport-Security minimal 1 tahun`);
    need(h["x-content-type-options"] === "nosniff", `${path}: X-Content-Type-Options: nosniff`);
    need(/^(strict-origin|no-referrer|same-origin)$/.test(h["referrer-policy"] ?? ""), `${path}: Referrer-Policy`);
  }
  for (const path of PAGES) {
    const policy = headersFor(config, path)["content-security-policy"] ?? "";
    const csp = Object.fromEntries(
      policy.split(";").map((d) => d.trim().split(/\s+/)).map(([name, ...values]) => [name, values.join(" ")]),
    );
    const exact = {
      "default-src": "'self'",
      "script-src": "'self'",
      "style-src": "'self'",
      "object-src": "'none'",
      "base-uri": "'none'",
      "form-action": "'self'",
      "frame-ancestors": "'none'",
    };
    for (const [name, value] of Object.entries(exact)) {
      need(csp[name] === value, `${path}: CSP ${name} harus ${value}`);
    }
    need(!/unsafe-|\*|https?:(\s|;|$)/.test(policy), `${path}: CSP memuat sumber yang terlalu longgar`);
  }
  return problems;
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
  const config = JSON.parse(readFileSync(join(root, "vercel.json"), "utf8"));
  const pages = readdirSync(dist).filter((f) => f.endsWith(".html"));
  const problems = [
    ...headerProblems(config),
    ...(pages.length ? [] : [`${dist}: tidak ada halaman HTML`]),
    ...pages.flatMap((f) => inlineProblems(f, readFileSync(join(dist, f), "utf8"))),
  ];
  if (problems.length) {
    console.error(`Header keamanan web gagal:\n- ${problems.join("\n- ")}`);
    process.exit(1);
  }
  console.log(`Header keamanan web lengkap; ${pages.length} halaman tanpa skrip/gaya inline`);
}
