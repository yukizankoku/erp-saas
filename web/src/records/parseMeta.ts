/**
 * Batas kepercayaan respons `GET /meta/models/{key}`: kunci tak dikenal diabaikan, tipe field tak
 * dikenal menjadi teks read-only, isi yang salah bentuk dibuang. Label kustom = teks biasa.
 */
import { PANELS } from "./meta";
import type { ActionMeta, BadgeToneName, FieldMeta, FieldType, LocalizedText, ModelMeta, SelectOption, StateMeta, WorkflowMeta } from "./meta";

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown): string | undefined => (typeof v === "string" && v !== "" ? v : undefined);
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const strings = (v: unknown): string[] => list(v).filter((x): x is string => typeof x === "string");

const TYPES: readonly string[] = ["text", "number", "money", "date", "datetime", "select", "boolean", "reference"] satisfies FieldType[];
const TONES: readonly string[] = ["neutral", "info", "success", "warning", "danger"] satisfies BadgeToneName[];
/** Path relatif API yang aman dipakai untuk request (tanpa `..`, `//`, query, atau origin lain). */
const SAFE_PATH = /^(\/[A-Za-z0-9_-]+)+$/;
/** `endpoints.audit_entity_type` bukan path, melainkan nama entitas (tanpa titik/garis miring). */
const SAFE_NAME = /^[A-Za-z0-9_]+$/;
const SAFE_SEGMENT = /^[A-Za-z0-9_-]+$/;

function localized(v: unknown): LocalizedText | undefined {
  if (!isObj(v)) return undefined;
  const id = str(v.id);
  const en = str(v.en);
  return id || en ? { id: id ?? en!, en: en ?? id! } : undefined;
}

function option(v: unknown): SelectOption[] {
  if (!isObj(v) || typeof v.value !== "string") return [];
  const label = localized(v.label);
  return [{ value: v.value, labelKey: str(v.labelKey) ?? v.value, ...(label ? { label } : {}) }];
}

function field(v: unknown): FieldMeta[] {
  if (!isObj(v)) return [];
  const key = str(v.key);
  if (!key) return [];
  const known = typeof v.type === "string" && TYPES.includes(v.type);
  const type = known ? (v.type as FieldType) : "text";
  const custom = v.custom === true;
  const currency = str(v.currency);
  // Filter field kustom hanya cocok-persis: datetime (presisi detik) dan uang tanpa mata uang tetap tak ditawarkan.
  const exactOnly = custom && (type === "datetime" || (type === "money" && !currency));
  const out: FieldMeta = {
    key,
    labelKey: str(v.labelKey) ?? key,
    type,
    required: v.required === true,
    readOnly: !known || v.readOnly === true,
    immutable: v.immutable === true,
    listDefault: v.listDefault === true,
    sortable: known && v.sortable === true,
    searchable: known && v.searchable === true,
    filterable: known && v.filterable === true && !exactOnly,
    groupable: known && v.groupable === true,
    filterOps: known ? strings(v.filterOps) : [],
    custom,
    multiple: v.multiple === true,
  };
  const label = localized(v.label);
  if (label) out.label = label;
  if (type === "select") out.options = list(v.options).flatMap(option);
  if (isObj(v.ref) && str(v.ref.model) && str(v.ref.labelField)) out.ref = { model: str(v.ref.model)!, labelField: str(v.ref.labelField)! };
  if (str(v.tab)) out.tab = str(v.tab);
  if (str(v.widget)) out.widget = str(v.widget);
  if (typeof v.maxLength === "number" && v.maxLength > 0) out.maxLength = v.maxLength;
  if (typeof v.scale === "number" && Number.isInteger(v.scale) && v.scale >= 0) out.scale = v.scale;
  if (currency) out.currency = currency;
  if (v.defaultValue !== undefined && v.defaultValue !== null) out.defaultValue = v.defaultValue;
  if (v.nullable === true) out.nullable = true;
  if (v.autoNumber === true) out.autoNumber = true;
  if (v.exportable === false) out.exportable = false;
  if (v.personal === true) out.personal = true;
  // `readPerm`/`writePerm` sengaja tak diambil: server sudah menyaring per user (`readOnly`).
  return [out];
}

function workflow(v: unknown): WorkflowMeta | undefined {
  if (!isObj(v) || !str(v.field)) return undefined;
  const states = list(v.states).flatMap((s): StateMeta[] =>
    isObj(s) && str(s.value)
      ? [{ value: str(s.value)!, labelKey: str(s.labelKey) ?? str(s.value)!, tone: TONES.includes(s.tone as string) ? (s.tone as BadgeToneName) : "neutral", ...(s.locked === true ? { locked: true } : {}) }]
      : [],
  );
  const actions = list(v.actions).flatMap((a): ActionMeta[] =>
    isObj(a) && str(a.key) && str(a.perm) && str(a.to)
      ? [{ key: str(a.key)!, labelKey: str(a.labelKey) ?? str(a.key)!, perm: str(a.perm)!, from: strings(a.from), to: str(a.to)!, risky: a.risky === true, ...(str(a.endpoint) && SAFE_SEGMENT.test(str(a.endpoint)!) ? { endpoint: str(a.endpoint)! } : {}) }]
      : [],
  );
  return { field: str(v.field)!, states, actions };
}

/** Melempar bila respons bukan metadata model sama sekali. */
export function parseModelMeta(raw: unknown): ModelMeta {
  if (!isObj(raw) || !str(raw.key) || !Array.isArray(raw.fields)) throw new Error("invalid model metadata");
  const key = str(raw.key)!;
  const actions = isObj(raw.actions) ? raw.actions : {};
  const endpoints = isObj(raw.endpoints) ? raw.endpoints : {};
  const wf = workflow(raw.workflow);
  return {
    key,
    labelKey: str(raw.labelKey) ?? key,
    pluralLabelKey: str(raw.pluralLabelKey) ?? str(raw.labelKey) ?? key,
    idKey: str(raw.idKey) ?? "id",
    titleField: str(raw.titleField),
    fields: raw.fields.flatMap(field),
    actions: Object.fromEntries(Object.entries(actions).map(([k, v]) => [k, v === true])),
    endpoints: Object.fromEntries(
      Object.entries(endpoints).filter(
        (e): e is [string, string] => typeof e[1] === "string" && (e[0] === "audit_entity_type" ? SAFE_NAME : SAFE_PATH).test(e[1]),
      ),
    ),
    // Panel tak dikenal diabaikan.
    panels: PANELS.filter((k) => list(raw.panels).some((p) => isObj(p) && p.key === k)),
    canAttach: list(raw.panels).some((p) => isObj(p) && p.key === "attachments" && p.upload === true),
    canDeleteFiles: list(raw.panels).some((p) => isObj(p) && p.key === "attachments" && p.delete === true),
    ...(wf ? { workflow: wf } : {}),
  };
}
