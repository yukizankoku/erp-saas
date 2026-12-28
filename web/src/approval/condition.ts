/**
 * Logika murni kondisi route untuk editor terstruktur. Grammar mengikuti
 * `backend/app/modules/approval/conditions.py` (ADR 0018 §3). Editor hanya mewakili satu predikat
 * atau satu grup datar `all`/`any`; bentuk lain tetap diisi sebagai JSON.
 */
export const FIELDS = ["amount", "company_id", "branch_id", "department_id", "category_ids", "custom"] as const;
export type Field = (typeof FIELDS)[number];
export type Op = "eq" | "ne" | "gt" | "gte" | "lt" | "lte" | "in" | "not_in" | "between" | "is_empty" | "contains_any";
export type ValueKind = "text" | "integer" | "boolean";
export type Match = "all" | "any";

export const MAX_ROWS = 20; // MAX_GROUP backend
export const MAX_VALUES = 100; // MAX_LIST backend

const NUM_OPS: Op[] = ["eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "between", "is_empty"];
const ID_OPS: Op[] = ["eq", "ne", "in", "not_in", "is_empty"];
const ORDER_OPS: Op[] = ["gt", "gte", "lt", "lte", "between"];
const LIST_OPS: Op[] = ["in", "not_in", "contains_any"];

export interface Row {
  id: number;
  field: Field;
  /** Kode dynamic field bila `field === "custom"`. */
  key: string;
  op: Op;
  /** Tipe JSON nilai (dipertahankan saat round-trip). */
  kind: ValueKind;
  values: string[];
  /**
   * Nominal dengan daftar bertipe campuran (`[100, "200.5"]`, #190): nilai mana yang aslinya angka JSON.
   * Backend membandingkan nominal sebagai Decimal, jadi angka dan teks desimal setara.
   */
  numeric?: boolean[];
}
export interface Model {
  match: Match;
  /** Satu baris tetap dibungkus `all`/`any` (mempertahankan bentuk asli). */
  wrapped: boolean;
  rows: Row[];
}

let nextId = 0;
export const newRow = (): Row => ({ id: ++nextId, field: "amount", key: "", op: "gt", kind: "text", values: [""] });
export const emptyModel = (): Model => ({ match: "all", wrapped: false, rows: [] });

export function opsFor(field: Field, kind: ValueKind): Op[] {
  if (field === "amount") return NUM_OPS;
  if (field === "category_ids") return ["contains_any", "is_empty"];
  if (field === "custom") return kind === "boolean" ? NUM_OPS.filter((o) => !ORDER_OPS.includes(o)) : NUM_OPS;
  return ID_OPS;
}

export const isListOp = (op: Op): boolean => LIST_OPS.includes(op);

/** Sesuaikan jumlah nilai dengan operator, mempertahankan isian yang sudah ada. */
export function withOp(row: Row, op: Op): Row {
  const [a = row.kind === "boolean" ? "true" : "", b = row.kind === "boolean" ? "true" : ""] = row.values;
  const values = op === "is_empty" ? [] : op === "between" ? [a, b] : isListOp(op) && row.values.length ? row.values : [a];
  return { ...row, op, values };
}

export function withField(row: Row, field: Field): Row {
  const op = field === "amount" ? "gt" : field === "category_ids" ? "contains_any" : "eq";
  return { id: row.id, field, key: "", kind: "text", op, values: [""] };
}

export function withKind(row: Row, kind: ValueKind): Row {
  const op = opsFor(row.field, kind).includes(row.op) ? row.op : "eq";
  return withOp({ id: row.id, field: row.field, key: row.key, op: row.op, kind, values: [] }, op);
}

const DECIMAL = /^-?\d+(\.\d+)?$/;
/** "50.000" hampir pasti lima puluh ribu, bukan 50: tiga angka di belakang titik ditolak di editor. */
const LOOKS_GROUPED = /\.\d{3}$/;
const INTEGER = /^-?(0|[1-9]\d*)$/;
const UUID = /^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$/i;
const CUSTOM_KEY = /^(?=.*[\p{L}\p{N}])[\p{L}\p{N}_]{1,64}$/u;
const isSafeIntegerText = (s: string) => INTEGER.test(s) && Number.isSafeInteger(Number(s));

export type RowError = "required" | "decimal" | "uuid" | "integer" | "key" | "range";
/** Kunci: `<rowId>.key` atau `<rowId>.<indeks nilai>`. */
export type RowErrors = Record<string, RowError>;

function valueError(row: Row, v: string): RowError | null {
  if (row.kind === "boolean") return v === "true" || v === "false" ? null : "required";
  if (v === "") return "required";
  if (row.field === "amount") return DECIMAL.test(v) && !LOOKS_GROUPED.test(v) ? null : "decimal";
  if (row.field !== "custom") return UUID.test(v) ? null : "uuid";
  if (row.kind === "integer") return isSafeIntegerText(v) ? null : "integer";
  return ORDER_OPS.includes(row.op) && !DECIMAL.test(v) ? "decimal" : null;
}

/** Bandingkan dua desimal string tanpa float (-1, 0, 1). */
export function compareDecimal(a: string, b: string): number {
  const split = (v: string) => {
    const negative = v.startsWith("-");
    const [int = "0", fraction = ""] = (negative ? v.slice(1) : v).split(".");
    return { negative, int, fraction };
  };
  const x = split(a);
  const y = split(b);
  const scale = Math.max(x.fraction.length, y.fraction.length);
  const big = (d: ReturnType<typeof split>) => (d.negative ? -1n : 1n) * BigInt(d.int + d.fraction.padEnd(scale, "0"));
  const diff = big(x) - big(y);
  return diff === 0n ? 0 : diff > 0n ? 1 : -1;
}

export function validate(model: Model): RowErrors {
  const out: RowErrors = {};
  for (const row of model.rows) {
    if (row.field === "custom" && !CUSTOM_KEY.test(row.key)) out[`${row.id}.key`] = "key";
    row.values.forEach((v, i) => {
      const e = valueError(row, v);
      if (e) out[`${row.id}.${i}`] = e;
    });
    // "antara 100 dan 1" tidak pernah terpenuhi; backend juga menolaknya (#190).
    const [low, high] = row.values;
    if (
      row.op === "between" && low !== undefined && high !== undefined &&
      !out[`${row.id}.0`] && !out[`${row.id}.1`] && DECIMAL.test(low) && DECIMAL.test(high) &&
      compareDecimal(low, high) > 0
    ) {
      out[`${row.id}.1`] = "range";
    }
  }
  return out;
}

/** Mode JSON: nominal string seperti "1.500" terbaca 1,5 (bukan seribu lima ratus) — beri peringatan. */
export function hasGroupedAmount(value: unknown): boolean {
  if (Array.isArray(value)) return value.some(hasGroupedAmount);
  if (!isObject(value)) return false;
  if (value.field === "amount" || (typeof value.field === "string" && value.field.startsWith("custom."))) {
    const values = Array.isArray(value.value) ? value.value : [value.value];
    if (values.some((v) => typeof v === "string" && DECIMAL.test(v) && LOOKS_GROUPED.test(v))) return true;
  }
  return Object.values(value).some((v) => typeof v === "object" && hasGroupedAmount(v));
}

type Scalar = string | number | boolean;

function scalar(row: Row, v: string, index: number): Scalar {
  if (row.kind === "boolean") return v === "true";
  // Nominal desimal selalu string; integer hanya bila aslinya integer dan masih presisi.
  if ((row.kind === "integer" || row.numeric?.[index]) && isSafeIntegerText(v)) return Number(v);
  return v;
}

function predicate(row: Row): Record<string, unknown> {
  const field = row.field === "custom" ? `custom.${row.key}` : row.field;
  if (row.op === "is_empty") return { field, op: row.op };
  const values = row.values.map((v, i) => scalar(row, v, i));
  return { field, op: row.op, value: isListOp(row.op) || row.op === "between" ? values : values[0] };
}

/** `null` = tanpa kondisi (route default). Panggil setelah `validate` bersih. */
export function serialize(model: Model): Record<string, unknown> | null {
  const [first] = model.rows;
  if (!first) return null;
  if (model.rows.length === 1 && !model.wrapped) return predicate(first);
  return { [model.match]: model.rows.map(predicate) };
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

function parseRow(node: unknown): Row | null {
  if (!isObject(node) || typeof node.field !== "string" || typeof node.op !== "string") return null;
  const custom = node.field.startsWith("custom.");
  if (!custom && (node.field === "custom" || !(FIELDS as readonly string[]).includes(node.field))) return null;
  const field = custom ? "custom" : (node.field as Field);
  const op = node.op as Op;
  const raw = op === "is_empty" ? [] : isListOp(op) || op === "between" ? node.value : [node.value];
  if (!Array.isArray(raw) || raw.length > MAX_VALUES || (op !== "is_empty" && raw.length === 0)) return null;
  if (op === "between" && raw.length !== 2) return null;
  const types = new Set(raw.map((v) => typeof v));
  // Nominal: angka & teks desimal setara di backend (Decimal), jadi daftar campuran tetap terwakili (#190).
  // Field kustom tidak: di sana "100" dan 100 dibandingkan berbeda.
  const mixedAmount = field === "amount" && types.size === 2 && types.has("number") && types.has("string");
  if (types.size > 1 && !mixedAmount) return null; // tipe campuran lain tidak terwakili
  const type = mixedAmount ? "string" : ([...types][0] ?? "string");
  const kind: ValueKind | null = type === "string" ? "text" : type === "number" ? "integer" : type === "boolean" ? "boolean" : null;
  if (!kind || (kind === "boolean" && field !== "custom") || (kind === "integer" && field !== "custom" && field !== "amount")) return null;
  if (!opsFor(field, kind).includes(op)) return null;
  // Input satu baris membuang baris baru, jadi teks berbaris-ganda tetap di mode JSON.
  if (raw.some((v) => typeof v === "string" && /[\r\n]/.test(v))) return null;
  if (raw.some((v) => typeof v === "number" && !Number.isSafeInteger(v))) return null;
  const row: Row = { ...newRow(), field, key: custom ? node.field.slice("custom.".length) : "", op, kind, values: raw.map(String) };
  return mixedAmount ? { ...row, numeric: raw.map((v) => typeof v === "number") } : row;
}

const canonical = (v: unknown): string =>
  JSON.stringify(v, (_, x: unknown) => (isObject(x) ? Object.fromEntries(Object.entries(x).sort(([a], [b]) => (a < b ? -1 : 1))) : x));

/** Kondisi → model editor, atau `null` bila tidak dapat diwakili tanpa kehilangan data. */
export function parseCondition(raw: unknown): Model | null {
  if (raw === null) return emptyModel();
  if (!isObject(raw)) return null;
  const match: Match = "any" in raw ? "any" : "all";
  const wrapped = "all" in raw || "any" in raw;
  const nodes: unknown = wrapped ? raw[match] : [raw];
  if (!Array.isArray(nodes) || nodes.length < 1 || nodes.length > MAX_ROWS) return null;
  const rows: Row[] = [];
  for (const node of nodes) {
    const row = parseRow(node);
    if (!row) return null;
    rows.push(row);
  }
  const model = { match, wrapped, rows };
  // Penjaga akhir: valid menurut editor dan kembali persis sama.
  return Object.keys(validate(model)).length === 0 && canonical(serialize(model)) === canonical(raw) ? model : null;
}

export type TextResult = { ok: true; value: Record<string, unknown> | null } | { ok: false; reason: "json" | "number" };

/** Teks JSON → objek kondisi. Angka pecahan/eksponen/terlalu besar ditolak: `JSON.parse` akan mengubahnya. */
export function parseText(text: string): TextResult {
  if (!text.trim()) return { ok: true, value: null };
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { ok: false, reason: "json" };
  }
  if (!isObject(value)) return { ok: false, reason: "json" };
  const numbers = text.replace(/"(?:\\.|[^"\\])*"/g, '""').match(/-?\d[\d.eE+-]*/g) ?? [];
  if (numbers.some((n) => !/^-?\d+$/.test(n) || !Number.isSafeInteger(Number(n)))) return { ok: false, reason: "number" };
  return { ok: true, value };
}

export interface Draft {
  mode: "editor" | "json";
  model: Model;
  text: string;
  /** Teks hasil model saat pindah ke JSON; bila tak diubah, model dipulihkan utuh (termasuk isian belum lengkap). */
  generated: string | null;
}
export const emptyDraft = (): Draft => ({ mode: "editor", model: emptyModel(), text: "", generated: null });

/** Isian awal untuk mengubah kondisi tersimpan; yang tak terwakili editor dibuka di mode JSON. */
export function draftOf(condition: Record<string, unknown> | null): Draft {
  const model = parseCondition(condition);
  return model ? { ...emptyDraft(), model } : { ...emptyDraft(), mode: "json", text: JSON.stringify(condition, null, 2) };
}

export function toJsonMode(draft: Draft): Draft {
  const value = serialize(draft.model);
  const text = value ? JSON.stringify(value) : "";
  return { ...draft, mode: "json", text, generated: text };
}

export function toEditorMode(draft: Draft): { draft: Draft } | { error: "json" | "number" | "unsupported" } {
  if (draft.text === draft.generated) return { draft: { ...draft, mode: "editor" } };
  const parsed = parseText(draft.text);
  if (!parsed.ok) return { error: parsed.reason };
  const model = parseCondition(parsed.value);
  return model ? { draft: { ...draft, mode: "editor", model, generated: null } } : { error: "unsupported" };
}

const TAG = { id: "id-ID", en: "en-US" } as const;

/** Format desimal string sesuai locale tanpa melewati float. */
export function formatDecimal(value: string, locale: keyof typeof TAG): string {
  if (!DECIMAL.test(value)) return value;
  const negative = value.startsWith("-");
  const [int = "0", fraction] = (negative ? value.slice(1) : value).split(".");
  const separator = new Intl.NumberFormat(TAG[locale]).formatToParts(1.5).find((p) => p.type === "decimal")?.value ?? ".";
  return `${negative ? "-" : ""}${new Intl.NumberFormat(TAG[locale]).format(BigInt(int))}${fraction ? separator + fraction : ""}`;
}

type Translate = (key: string, params?: Record<string, string | number>) => string;

/** Kalimat terlokalisasi. `names`: UUID huruf kecil → nama company/cabang (selain itu awalan UUID). */
export function describe(model: Model, t: Translate, locale: keyof typeof TAG, names: Readonly<Record<string, string>> = {}): string {
  const value = (row: Row, v: string): string => {
    if (row.kind === "boolean") return t(v === "true" ? "common.yes" : "common.no");
    if (row.field === "amount" || row.kind === "integer") return formatDecimal(v, locale);
    if (row.field === "custom") return `"${v}"`;
    return names[v.toLowerCase()] ?? v.slice(0, 8);
  };
  const sentence = (row: Row): string => {
    const field = row.field === "custom" ? t("approval_flows.cond.field.custom_named", { key: row.key }) : t(`approval_flows.cond.field.${row.field}`);
    const values = row.values.map((v) => value(row, v));
    const tail = row.op === "between" ? values.join(` ${t("approval_flows.cond.and")} `) : values.join(", ");
    return [field, t(`approval_flows.cond.op.${row.op}`), tail].filter(Boolean).join(" ");
  };
  return model.rows.map(sentence).join(` ${t(model.match === "all" ? "approval_flows.cond.and" : "approval_flows.cond.or")} `);
}
