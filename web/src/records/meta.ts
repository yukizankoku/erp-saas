/**
 * Kontrak metadata model (CORE-UX-01..03, ADR 0019). Diisi dari `GET /meta/models/{key}` (lihat
 * `parseMeta.ts`) atau statis (demo/test).
 */

export type FieldType = "text" | "number" | "money" | "date" | "datetime" | "select" | "boolean" | "reference";
export type Row = Record<string, unknown>;
/** Resolver permission: `true` bila user boleh. */
export type Can = (perm: string) => boolean;

/** Teks bebas dari admin tenant (field kustom): hanya boleh dirender sebagai teks biasa. */
export interface LocalizedText {
  id: string;
  en: string;
}

export interface SelectOption {
  value: string;
  /** Kunci i18n. */
  labelKey: string;
  /** Label field kustom; mengalahkan `labelKey`. */
  label?: LocalizedText;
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
  /** Izinkan group by untuk tipe text (select/boolean/reference otomatis boleh); `false` = dilarang. */
  groupable?: boolean;
  /** Label field kustom; mengalahkan `labelKey`. */
  label?: LocalizedText;
  /** `false` = header tak bisa diurutkan; tak diisi (demo) = bisa. */
  sortable?: boolean;
  searchable?: boolean;
  readOnly?: boolean;
  /** `false` = tampil di layar, tetapi tidak masuk berkas ekspor. */
  exportable?: boolean;
  /** Data pribadi (mis. email kontak): tidak ditulis ke penyimpanan browser. */
  personal?: boolean;
  /** Hanya bisa diisi saat buat. */
  immutable?: boolean;
  /** Operator filter yang diterima server. */
  filterOps?: string[];
  custom?: boolean;
  multiple?: boolean;
  maxLength?: number;
  widget?: string;
  /** Digit di belakang koma; 0 = bilangan bulat. */
  scale?: number;
  /** Mata uang tetap (money field kustom). */
  currency?: string;
  /** Nilai awal record baru, dalam bentuk nilai API. */
  defaultValue?: unknown;
  /** Dikosongkan = `null`, bukan teks kosong. */
  nullable?: boolean;
  /** Kunci i18n keterangan di bawah isian (diatur halaman). */
  hintKey?: string;
  /** Kosong saat buat = server mengisi nomor dari seri penomoran; wajib setelah record ada. */
  autoNumber?: boolean;
  /** Saran isian teks (diatur halaman). */
  suggestions?: string[];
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
  /** Isi record tidak bisa diubah selama berstatus ini. */
  locked?: boolean;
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
  /** Sufiks di bawah `endpoints.base/{id}`. */
  endpoint?: string;
}

export interface WorkflowMeta {
  /** Field yang menyimpan status. */
  field: string;
  /** Urutan tampil di status bar. */
  states: StateMeta[];
  actions: ActionMeta[];
}

export const PANELS = ["audit", "approval", "attachments"] as const;
export type PanelKey = (typeof PANELS)[number];

export interface ModelMeta {
  key: string;
  labelKey: string;
  pluralLabelKey: string;
  /** Field id baris; default `id`. */
  idKey?: string;
  fields: FieldMeta[];
  workflow?: WorkflowMeta;
  titleField?: string;
  /** Hak CRUD user (create/edit/delete/...); hanya petunjuk UI, server tetap otoritatif. */
  actions?: Record<string, boolean>;
  endpoints?: Record<string, string>;
  /** Panel samping yang diizinkan server (ADR 0019 §4). */
  panels?: PanelKey[];
  /** Boleh menambah lampiran; hanya petunjuk UI. */
  canAttach?: boolean;
  canDeleteFiles?: boolean;
}

/** Label terjemahan: label kustom sesuai locale, selain itu `t(labelKey)`. */
export function labelText(item: { labelKey: string; label?: LocalizedText }, t: (k: string) => string, locale: string): string {
  if (item.label) {
    const own = locale === "en" ? item.label.en : item.label.id;
    const text = own || item.label.id || item.label.en;
    if (text) return text;
  }
  return t(item.labelKey);
}

export const canRead = (f: FieldMeta, can: Can) => !f.readPerm || can(f.readPerm);
export const canWrite = (f: FieldMeta, can: Can) => !f.readOnly && (!f.writePerm || can(f.writePerm));
export const isSortable = (f: FieldMeta) => f.sortable !== false;
export const readableFields = (m: ModelMeta, can: Can) => m.fields.filter((f) => canRead(f, can));

/** Field yang boleh dipakai group by / saved view: boleh dibaca dan bertipe bisa dikelompokkan. */
export const groupableFields = (m: ModelMeta, can: Can) =>
  readableFields(m, can).filter((f) => f.groupable !== false && (f.type === "select" || f.type === "boolean" || f.type === "reference" || (f.type === "text" && f.groupable)));

export function allowedActions(m: ModelMeta, state: string | undefined, can: Can): ActionMeta[] {
  return (m.workflow?.actions ?? []).filter((a) => !!state && a.from.includes(state) && can(a.perm));
}

/** Gabungkan versi terbaru: yang belum disentuh pengguna ikut `after`, yang sudah diubah dipertahankan. */
export function rebase<T extends object>(current: T, before: T, after: T): T {
  const out = { ...current } as Record<string, unknown>;
  for (const [k, v] of Object.entries(after)) {
    if (out[k] === (before as Record<string, unknown>)[k]) out[k] = v;
  }
  return out as T;
}

/** Sebutan satu record untuk manusia: kode, atau kolom judulnya. */
export const rowTitle = (model: ModelMeta, row: Row) => String(row.code ?? row[model.titleField ?? "name"] ?? row[model.idKey ?? "id"] ?? "");

/** Pengganti label yang tak tersedia. Ujung id: awal UUIDv7 adalah waktu, sama untuk record berdekatan. */
export const shortId = (id: string) => id.slice(-8);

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
