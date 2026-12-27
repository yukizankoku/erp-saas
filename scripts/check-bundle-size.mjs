// Anggaran performa (PRD §10.1): JS awal (app shell) ≤ 200 KB gzip; setiap chunk lazy ≤ 100 KB gzip.
// CI gagal bila terlampaui. JS awal = script modul entry + `modulepreload` di index.html, yaitu yang
// diunduh sebelum halaman pertama tampil. Chunk lazy (halaman, modul, katalog bahasa kedua) dihitung
// per chunk; totalnya hanya dilaporkan.
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const INITIAL_LIMIT_KB = 200;
const CHUNK_LIMIT_KB = 100;
const dist = process.argv[2] ?? "dist";
const assets = join(dist, "assets");

const fail = (message) => {
  console.error(message);
  process.exit(1);
};
const kb = (bytes) => (bytes / 1024).toFixed(1);

const html = readFileSync(join(dist, "index.html"), "utf8");
const tags = html.match(/<(?:script|link)\b[^>]*>/g) ?? [];
const initial = new Set();
for (const tag of tags) {
  const isEntry = /^<script\b/.test(tag) && /\btype="module"/.test(tag);
  const isPreload = /^<link\b/.test(tag) && /\brel="modulepreload"/.test(tag);
  const url = /\b(?:src|href)="\/?(assets\/[^"]+\.js)"/.exec(tag)?.[1];
  if ((isEntry || isPreload) && url) initial.add(url);
}
if (initial.size === 0) fail("JS awal tidak ditemukan di index.html (pola build berubah?)");
for (const url of initial) {
  if (!existsSync(join(dist, url))) fail(`JS awal ${url} tidak ada di ${dist}`);
}

let initialBytes = 0;
let totalBytes = 0;
let largestLazy = { name: "-", bytes: 0 };
const oversized = [];
for (const name of readdirSync(assets)) {
  const file = join(assets, name);
  if (!name.endsWith(".js") || !statSync(file).isFile()) continue;
  const bytes = gzipSync(readFileSync(file)).length;
  totalBytes += bytes;
  if (initial.has(`assets/${name}`)) {
    initialBytes += bytes;
  } else {
    if (bytes > largestLazy.bytes) largestLazy = { name, bytes };
    if (bytes > CHUNK_LIMIT_KB * 1024) oversized.push(`${name} ${kb(bytes)} KB`);
  }
}

const summary =
  `JS awal ${kb(initialBytes)} KB gzip (anggaran ${INITIAL_LIMIT_KB} KB, ${initial.size} file); ` +
  `chunk lazy terbesar ${largestLazy.name} ${kb(largestLazy.bytes)} KB (anggaran ${CHUNK_LIMIT_KB} KB); ` +
  `total semua JS ${kb(totalBytes)} KB`;
if (initialBytes > INITIAL_LIMIT_KB * 1024) fail(`Melebihi anggaran JS awal. ${summary}`);
if (oversized.length > 0) fail(`Chunk lazy melebihi ${CHUNK_LIMIT_KB} KB: ${oversized.join(", ")}. ${summary}`);
console.log(summary);
