/** Isian form field kustom ↔ definisi di API (ADR 0014). Aturan akhir tetap di server. */
import type { Definition, DefinitionUpdate } from "./api";

export const FIELD_TYPES = ["text", "integer", "decimal", "money", "date", "datetime", "boolean", "choice", "multi_choice", "relation", "file"] as const;
export type CustomType = (typeof FIELD_TYPES)[number];

export interface Option {
  /** Nilai yang tersimpan di data; kosong = opsi baru, dibuat dari labelnya saat disimpan. */
  value: string;
  id: string;
  en: string;
}
export interface Values {
  label_id: string;
  label_en: string;
  help_id: string;
  help_en: string;
  field_type: CustomType;
  options: Option[];
  target_model: string;
  currency: string;
  scale: string;
  min: string;
  max: string;
  max_length: string;
  required: boolean;
  filterable: boolean;
  personal: boolean;
  visible: string[] | null;
  editable: string[] | null;
  sort_order: string;
  active: boolean;
}
export const BLANK: Values = {
  label_id: "", label_en: "", help_id: "", help_en: "", field_type: "text",
  options: [{ value: "", id: "", en: "" }],
  target_model: "", currency: "", scale: "2", min: "", max: "", max_length: "255",
  required: false, filterable: false, personal: false, visible: null, editable: null, sort_order: "0", active: true,
}; // prettier-ignore

const isNumber = (type: CustomType) => type === "integer" || type === "decimal" || type === "money";
export const hasLimits = isNumber;
export const hasScale = (type: CustomType) => type === "decimal" || type === "money";
export const isChoice = (type: CustomType) => type === "choice" || type === "multi_choice";
const text = (v: unknown) => (v === undefined || v === null ? "" : String(v));

/** Label → kode `a-z0-9_`: "Kelas Pelanggan" → `kelas_pelanggan`. */
export function slug(label: string, limit: number): string {
  const plain = label.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  return plain.replace(/[^a-z0-9]+/g, "_").replace(/^_+/, "").slice(0, limit).replace(/_+$/, "");
}
/** Kode field harus diawali huruf. */
export const keyFrom = (label: string) => slug(label.replace(/^[^\p{L}]+/u, ""), 40);
export const FIELD_KEY_RE = /^[a-z][a-z0-9_]{0,39}$/;

export function valuesOf(d: Definition): Values {
  const c = d.config;
  const options = (c.options as { value: string; label: { id?: string; en?: string } }[] | undefined) ?? [];
  return {
    label_id: d.label.id ?? "",
    label_en: d.label.en ?? "",
    help_id: d.help_text.id ?? "",
    help_en: d.help_text.en ?? "",
    field_type: d.field_type as CustomType,
    options: options.map((o) => ({ value: o.value, id: o.label.id ?? "", en: o.label.en ?? "" })),
    target_model: text(c.target_model),
    currency: text(c.currency),
    scale: text(c.scale ?? BLANK.scale),
    min: text(c.min),
    max: text(c.max),
    max_length: text(c.max_length ?? BLANK.max_length),
    required: d.required,
    filterable: d.filterable,
    personal: d.personal,
    visible: d.visible_role_ids,
    editable: d.editable_role_ids,
    sort_order: String(d.sort_order),
    active: d.active,
  };
}

const localized = (id: string, en: string) => ({ ...(id.trim() ? { id: id.trim() } : {}), ...(en.trim() ? { en: en.trim() } : {}) });

/** Opsi baru mendapat nilai unik dari labelnya; opsi lama mempertahankan nilainya. */
export function optionsOf(options: Option[]): { value: string; label: Record<string, string> }[] {
  const used = new Set(options.map((o) => o.value).filter(Boolean));
  return options
    .filter((o) => o.value || o.id.trim() || o.en.trim())
    .map((o) => {
      let value = o.value;
      if (!value) {
        const base = slug(o.id || o.en, 56) || "opsi";
        value = base;
        for (let n = 2; used.has(value); n++) value = `${base}_${n}`;
        used.add(value);
      }
      return { value, label: localized(o.id, o.en) };
    });
}

/** Bilangan bulat dikirim sebagai angka JSON bila aman; desimal selalu string (tanpa float). */
function limit(type: CustomType, raw: string): number | string {
  const v = raw.trim();
  return type === "integer" && /^-?\d+$/.test(v) && Number.isSafeInteger(Number(v)) ? Number(v) : v;
}

/** `kept`: config tersimpan; yang tak ada di form (mis. batas tanggal) dipertahankan. */
function configOf(v: Values, kept: Record<string, unknown>): Record<string, unknown> {
  const type = v.field_type;
  const out: Record<string, unknown> = { ...kept };
  const put = (key: string, value: unknown) => {
    if (value === "") delete out[key];
    else out[key] = value;
  };
  if (type === "text") put("max_length", v.max_length.trim() ? Number(v.max_length) : "");
  if (isNumber(type)) for (const k of ["min", "max"] as const) put(k, limit(type, v[k]));
  if (hasScale(type)) put("scale", Number(v.scale));
  if (type === "money") put("currency", v.currency.trim().toUpperCase());
  if (isChoice(type)) out.options = optionsOf(v.options);
  if (type === "relation") out.target_model = v.target_model;
  return out;
}

export function bodyOf(v: Values, kept: Record<string, unknown> = {}) {
  return {
    label: localized(v.label_id, v.label_en),
    help_text: localized(v.help_id, v.help_en),
    config: configOf(v, kept),
    required: v.required,
    filterable: v.filterable,
    personal: v.personal,
    visible_role_ids: v.visible,
    editable_role_ids: v.editable,
    sort_order: Number(v.sort_order || 0),
    active: v.active,
  };
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** Hanya properti yang diubah pengguna. */
export function changesOf(v: Values, base: Definition): DefinitionUpdate {
  const before = bodyOf(valuesOf(base), base.config);
  const entries = Object.entries(bodyOf(v, base.config)).filter(([k, value]) => !same(value, before[k as keyof typeof before]));
  return Object.fromEntries(entries) as DefinitionUpdate;
}

/** Versi baru dari server: isian yang belum disentuh ikut versi baru, yang sudah diubah dipertahankan. */
export function mergeValues(form: Values, base: Definition, fresh: Definition): Values {
  const before = valuesOf(base);
  const after = valuesOf(fresh);
  const kept = Object.entries(form).filter(([k, value]) => !same(value, before[k as keyof Values]));
  return { ...after, ...(Object.fromEntries(kept) as Partial<Values>) };
}

export type FormErrors = Partial<Record<"label" | "field_key" | "options" | "target_model" | "currency" | "scale" | "limits" | "max_length" | "sort_order", string>>;

/** Kesalahan yang bisa diketahui sebelum dikirim → kunci i18n. */
export function validate(v: Values, fieldKey: string | null): FormErrors {
  const out: FormErrors = {};
  const type = v.field_type;
  if (!v.label_id.trim()) out.label = "custom_fields.err.label";
  if (fieldKey !== null && !FIELD_KEY_RE.test(fieldKey)) out.field_key = "custom_fields.err.key";
  if (isChoice(type)) {
    const filled = v.options.filter((o) => o.value || o.id.trim() || o.en.trim());
    if (filled.length === 0 || filled.some((o) => !o.id.trim())) out.options = "custom_fields.err.options";
  }
  if (type === "relation" && !v.target_model) out.target_model = "custom_fields.err.target";
  if (type === "money" && v.currency.trim() && !/^[A-Za-z]{3}$/.test(v.currency.trim())) out.currency = "custom_fields.err.currency";
  if (hasScale(type) && !/^[0-6]$/.test(v.scale.trim())) out.scale = "custom_fields.err.scale";
  if (isNumber(type)) {
    const shape = type === "integer" ? /^-?\d+$/ : /^-?\d+(\.\d+)?$/;
    if ([v.min, v.max].some((n) => n.trim() && !shape.test(n.trim()))) out.limits = type === "integer" ? "custom_fields.err.limits_integer" : "custom_fields.err.limits";
  }
  if (type === "text" && !(/^\d{1,4}$/.test(v.max_length.trim()) && Number(v.max_length) >= 1 && Number(v.max_length) <= 4000)) out.max_length = "custom_fields.err.max_length";
  if (!/^-?\d{0,6}$/.test(v.sort_order.trim())) out.sort_order = "custom_fields.err.sort_order";
  return out;
}
