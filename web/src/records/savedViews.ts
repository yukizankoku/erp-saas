import { ApiError } from "@erp/api-client";
import type { ApiClient, components } from "@erp/api-client";

import { companyHeaders } from "./api";
import { safeGet, safeSet } from "./meta";

export const VIEW_NAME_MAX = 60;

export interface SavedView {
  /** Hanya tampilan di server. */
  id?: string;
  name: string;
  search: string;
  filters: Record<string, string>;
  sort: { key: string; dir: "asc" | "desc" } | null;
  /** Kunci kolom terlihat. */
  columns: string[];
  groupBy: string | null;
  isDefault?: boolean;
}

export interface SavedViewStore {
  list(): Promise<SavedView[]>;
  /** Simpan tampilan baru. */
  save(view: SavedView): Promise<void>;
  remove(view: SavedView): Promise<void>;
  setDefault(view: SavedView, on: boolean): Promise<void>;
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

function readLocal(key: string): SavedView[] {
  const raw = safeGet(key);
  if (!raw) return [];
  try {
    const arr: unknown = JSON.parse(raw);
    return Array.isArray(arr) ? arr.filter(isView) : [];
  } catch {
    return [];
  }
}

/** localStorage di `key`: hanya untuk halaman contoh (tanpa API); aman bila storage melempar/kosong/rusak. */
export function createLocalSavedViewStore(key: string): SavedViewStore {
  const write = (v: SavedView[]) => safeSet(key, JSON.stringify(v));
  return {
    async list() {
      return readLocal(key);
    },
    async save(view) {
      const all = readLocal(key).filter((v) => v.name !== view.name);
      write([...all, { ...view, isDefault: view.isDefault || undefined }]);
    },
    async remove(view) {
      write(readLocal(key).filter((v) => v.name !== view.name));
    },
    async setDefault(view, on) {
      write(readLocal(key).map((v) => ({ ...v, isDefault: (on && v.name === view.name) || undefined })));
    },
  };
}

type ViewRead = components["schemas"]["ViewRead"];

const fromServer = ({ id, name, definition: d, is_default }: ViewRead): SavedView => ({
  id,
  name,
  search: d.search ?? "",
  filters: d.filters ?? {},
  sort: d.sort ?? null,
  columns: d.columns ?? [],
  groupBy: d.groupBy ?? null,
  isDefault: is_default || undefined,
});

/** Penolakan yang tak akan berubah bila diulang: nama sudah ada, batas jumlah, isi tak diterima, model tak boleh diakses. */
const hopeless = (e: unknown) =>
  e instanceof ApiError && ["view.name_conflict", "view.limit_reached", "request.invalid", "meta.model_unknown"].includes(e.code ?? "");

export interface ApiSavedViewOptions {
  /** Klien milik pengguna dan tenant ini (ADR 0006): jangan diganti setelah menunggu jaringan. */
  client: ApiClient["client"];
  model: string;
  companyId: string;
  /** Kunci localStorage lama; isinya diunggah sekali lalu dihapus. */
  legacyKey?: string;
}

export function createApiSavedViewStore({ client, model, companyId, legacyKey }: ApiSavedViewOptions): SavedViewStore {
  const headers = companyHeaders(companyId);
  const at = (view: SavedView) => ({ params: { path: { view_id: view.id! } }, headers });
  const fetchList = async () => {
    const { data } = await client.GET("/api/v1/views", { params: { query: { model } }, headers });
    return (data?.items ?? []).map(fromServer);
  };
  const create = ({ name, search, filters, sort, columns, groupBy }: SavedView, isDefault: boolean) =>
    client.POST("/api/v1/views", {
      headers,
      body: {
        model,
        name,
        definition: { search: search ?? "", filters, sort, columns, groupBy: groupBy ?? null },
        is_default: isDefault,
      },
    });

  /** Kunci lokal adalah penandanya: tiap tampilan yang selesai dikeluarkan, yang gagal sementara dicoba lagi nanti. */
  async function migrate(key: string, server: SavedView[]): Promise<boolean> {
    if (safeGet(key) === null) return false;
    // Default yang sudah dipilih di server (perangkat lain) tidak ditimpa.
    let hasDefault = server.some((v) => v.isDefault);
    try {
      for (const view of readLocal(key)) {
        const isDefault = !!view.isDefault && !hasDefault;
        try {
          await create(view, isDefault);
          hasDefault ||= isDefault;
        } catch (e) {
          if (!hopeless(e)) throw e;
        }
        safeSet(key, JSON.stringify(readLocal(key).filter((v) => v.name !== view.name)));
      }
      safeSet(key, null);
    } catch {
      // Jaringan, baca-saja, atau sesi berganti: daftar server tetap dipakai.
    }
    return true;
  }

  return {
    async list() {
      const views = await fetchList();
      return legacyKey && (await migrate(legacyKey, views)) ? fetchList() : views;
    },
    async save(view) {
      await create(view, !!view.isDefault);
    },
    async remove(view) {
      await client.DELETE("/api/v1/views/{view_id}", at(view));
    },
    async setDefault(view, on) {
      if (on) await client.PUT("/api/v1/views/{view_id}/default", at(view));
      else await client.DELETE("/api/v1/views/{view_id}/default", at(view));
    },
  };
}
