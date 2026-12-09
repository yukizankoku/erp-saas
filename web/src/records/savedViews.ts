import { safeGet, safeSet } from "./meta";

export const VIEW_NAME_MAX = 60;

export interface SavedView {
  name: string;
  search: string;
  filters: Record<string, string>;
  sort: { key: string; dir: "asc" | "desc" } | null;
  /** Kunci kolom terlihat. */
  columns: string[];
  groupBy: string | null;
  isDefault?: boolean;
}

/** Penyimpanan saved view; implementasi backend menyusul (antarmuka tetap). */
export interface SavedViewStore {
  list(): SavedView[];
  /** Simpan (upsert berdasarkan nama). */
  save(view: SavedView): void;
  remove(name: string): void;
  /** `null` = tanpa default. */
  setDefault(name: string | null): void;
}

export function validateViewName(name: string, existing: SavedView[]): "required" | "tooLong" | "duplicate" | null {
  const n = name.trim();
  if (!n) return "required";
  if (n.length > VIEW_NAME_MAX) return "tooLong";
  if (existing.some((v) => v.name.toLowerCase() === n.toLowerCase())) return "duplicate";
  return null;
}

const isView = (v: unknown): v is SavedView =>
  !!v && typeof v === "object" && typeof (v as SavedView).name === "string" &&
  Array.isArray((v as SavedView).columns) && typeof (v as SavedView).filters === "object" && (v as SavedView).filters !== null &&
  ((v as SavedView).sort === null || typeof (v as SavedView).sort === "object");

/** localStorage per model; aman bila storage melempar/kosong/rusak. */
export function createLocalSavedViewStore(modelKey: string): SavedViewStore {
  const key = `erp.views.${modelKey}`;
  const read = (): SavedView[] => {
    const raw = safeGet(key);
    if (!raw) return [];
    try {
      const arr: unknown = JSON.parse(raw);
      return Array.isArray(arr) ? arr.filter(isView) : [];
    } catch {
      return [];
    }
  };
  const write = (v: SavedView[]) => safeSet(key, JSON.stringify(v));
  return {
    list: read,
    save(view) {
      const all = read().filter((v) => v.name !== view.name);
      write([...all, { ...view, isDefault: view.isDefault || undefined }]);
    },
    remove(name) {
      write(read().filter((v) => v.name !== name));
    },
    setDefault(name) {
      write(read().map((v) => ({ ...v, isDefault: v.name === name || undefined })));
    },
  };
}
