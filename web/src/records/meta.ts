/** Kontrak metadata model (CORE-UX-01..03). Nanti diisi dari endpoint backend; sekarang statis/mock. */

export type FieldType = "text" | "number" | "money" | "date" | "datetime" | "select" | "boolean" | "reference";
export type Row = Record<string, unknown>;
/** Resolver permission: `true` bila user boleh. */
export type Can = (perm: string) => boolean;

export interface SelectOption {
  value: string;
  /** Kunci i18n. */
  labelKey: string;
}

export interface FieldMeta {
  key: string;
  /** Kunci i18n label. */
  labelKey: string;
  type: FieldType;
  required?: boolean;
  /** Tanpa kode = selalu boleh. Tanpa izin baca, field tidak dirender (list maupun form). */
  readPerm?: string;
  /** Tanpa izin tulis, field tampil read-only di form. */
  writePerm?: string;
  /** Tampil di list secara default (default true). */
  listDefault?: boolean;
  filterable?: boolean;
  /** Kunci i18n tab form; default `records.tab.general`. */
  tab?: string;
  options?: SelectOption[];
  /** Rujukan (type reference): nilai disimpan sebagai id; label diambil dari `row[ref.labelField]`. */
  ref?: { model: string; labelField: string };
  /** Izinkan group by untuk tipe text (select/boolean/reference otomatis boleh). */
  groupable?: boolean;
}

export interface LookupItem {
  id: string;
  label: string;
}
/** Sumber pencarian untuk field reference (nanti: endpoint backend). */
export interface LookupSource {
  search(q: string): Promise<LookupItem[]>;
}

export type BadgeToneName = "neutral" | "info" | "success" | "warning" | "danger";

export interface StateMeta {
  value: string;
  labelKey: string;
  tone: BadgeToneName;
}

export interface ActionMeta {
  key: string;
  labelKey: string;
  /** Permission yang dibutuhkan. */
  perm: string;
  /** State asal yang mengizinkan aksi ini. */
  from: string[];
  /** State tujuan setelah aksi sukses. */
  to: string;
  /** Aksi berisiko wajib konfirmasi. */
  risky?: boolean;
}

export interface WorkflowMeta {
  /** Field yang menyimpan status. */
  field: string;
  /** Urutan tampil di status bar. */
  states: StateMeta[];
  actions: ActionMeta[];
}

export interface ModelMeta {
  key: string;
  labelKey: string;
  pluralLabelKey: string;
  /** Field id baris; default `id`. */
  idKey?: string;
  fields: FieldMeta[];
  workflow?: WorkflowMeta;
}

export const canRead = (f: FieldMeta, can: Can) => !f.readPerm || can(f.readPerm);
export const canWrite = (f: FieldMeta, can: Can) => !f.writePerm || can(f.writePerm);
export const readableFields = (m: ModelMeta, can: Can) => m.fields.filter((f) => canRead(f, can));

/** Field yang boleh dipakai group by / saved view: boleh dibaca dan bertipe bisa dikelompokkan. */
export const groupableFields = (m: ModelMeta, can: Can) =>
  readableFields(m, can).filter((f) => f.type === "select" || f.type === "boolean" || f.type === "reference" || (f.type === "text" && f.groupable));

export function allowedActions(m: ModelMeta, state: string | undefined, can: Can): ActionMeta[] {
  return (m.workflow?.actions ?? []).filter((a) => !!state && a.from.includes(state) && can(a.perm));
}

export function safeGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
export function safeSet(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* penyimpanan diblokir/penuh: abaikan */
  }
}
