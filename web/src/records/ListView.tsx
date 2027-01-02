import { Badge, Button, Input, Select } from "@erp/ui";
import { Suspense, lazy, useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { isForbidden, useErrorMessage } from "../auth/errors";
import { useOptionalAuth } from "../auth/AuthProvider";
import { tenantUserKey } from "../auth/userStorage";
import { useI18n } from "../i18n-context";
import { useApiLookupSource, useRefLabels } from "./ApiLookup";
import type { ListDataSource, ListQuery } from "./datasource";
import { ExportMenu } from "./ExportMenu";
import { formatCell, isNumeric } from "./format";
import { Lookup } from "./Lookup";
import { UNREADABLE } from "./decimal";
import { NumberInput } from "./NumberInput";
import { groupableFields, isSortable, labelText, readableFields, rowTitle, safeGet, safeSet, shortId } from "./meta";
import { VIEW_NAME_MAX, createApiSavedViewStore, createLocalSavedViewStore, validateViewName } from "./savedViews";
import type { SavedView, SavedViewStore } from "./savedViews";
import { useListPages } from "./useListPages";
import type { ListFilter, PagesState } from "./useListPages";
import type { Can, FieldMeta, ModelMeta, Row, LookupSource } from "./meta";

/** Jarang dipakai: dimuat saat tombol Impor ditekan. */
const ImportDialog = lazy(() => import("./ImportDialog"));

const ROW_H = 41; // 40px isi + 1px garis
const OVERSCAN = 5;

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setV(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return v;
}

function loadCols(key: string, all: string[]): string[] | null {
  const raw = safeGet(key);
  if (!raw) return null;
  try {
    const arr: unknown = JSON.parse(raw);
    return Array.isArray(arr) ? all.filter((k) => arr.includes(k)) : null;
  } catch {
    return null;
  }
}

export interface ListViewProps {
  model: ModelMeta;
  dataSource: ListDataSource;
  can: Can;
  onOpen?: (row: Row) => void;
  onCreate?: () => void;
  /** Slot aksi massal. `select(rows)` mengganti pilihan, mis. mengosongkannya setelah aksi selesai. */
  bulkActions?: (selected: Row[], select: (rows: Row[]) => void) => ReactNode;
  /** Tinggi viewport baris (px). */
  height?: number;
  pageSize?: number;
  debounceMs?: number;
  /** Penyimpanan saved view; default server (mode API), atau localStorage pada halaman contoh. */
  viewStore?: SavedViewStore;
  /** Kolom aksi di ujung baris. */
  rowActions?: (row: Row) => ReactNode;
  /** Id yang sudah dihapus lewat aksi baris: dikeluarkan dari pilihan. */
  gone?: string[];
  /** `false` = tanpa checkbox pilih baris. */
  selectable?: boolean;
  /** Opsi untuk field reference (label sel/grup + filter dropdown). */
  fieldOptions?: Record<string, FieldOptions>;
  /** Teks khusus halaman. */
  messages?: Partial<Record<"search" | "empty" | "emptyFiltered" | "error" | "forbidden", string>>;
  /** Naikkan untuk memuat ulang (setelah simpan/hapus) tanpa kehilangan posisi. */
  reloadKey?: number;
  /** Baris yang sedang ada di memori. */
  onRows?: (rows: Row[]) => void;
  /** Mode API (company aktif, "" = tanpa company): label & filter relasi diambil lewat API model target. */
  companyId?: string;
  /** Dipanggil setelah impor menyimpan data; daftar ini sudah memuat ulang sendiri. */
  onImported?: () => void;
}

export interface FieldOptions {
  options: { value: string; label: string }[];
  filterLabel?: string;
  allLabel?: string;
  /** Filter lewat pencarian server; `options` hanya label yang sudah diketahui. */
  lookup?: LookupSource;
}

/** Tanpa tampilan: melaporkan label & sumber pencarian satu relasi ke daftar. */
function ApiRef({ field, companyId, ids, onOptions }: { field: FieldMeta; companyId: string; ids: string[]; onOptions: (key: string, o: FieldOptions) => void }) {
  const source = useApiLookupSource(field.ref!.model, companyId);
  // Label biasanya sudah ada di baris (`<field>_label`): target hanya dibaca bila ada yang kurang.
  const labels = useRefLabels(ids.length ? source : null, ids);
  useEffect(() => {
    if (source) onOptions(field.key, { options: labels, lookup: source });
  }, [source, labels, field.key, onOptions]);
  return null;
}
const isRef = (f: FieldMeta) => f.type === "reference" && f.ref !== undefined;

type Item =
  | { kind: "group"; key: string; label: string; count: number; collapsed: boolean }
  | { kind: "row"; row: Row }
  | { kind: "pending"; failed: boolean };

export function ListView({
  model, dataSource, can, onOpen, onCreate, bulkActions, height = 400, pageSize: initialSize = 100, debounceMs = 300, viewStore,
  rowActions, selectable = true, fieldOptions: pageOptions, messages, reloadKey = 0, onRows, companyId, onImported, gone,
}: ListViewProps) {
  const { t, locale, timeZone } = useI18n();
  const [importing, setImporting] = useState(false);
  const [imports, setImports] = useState(0);
  const [refOptions, setRefOptions] = useState<Record<string, FieldOptions>>({});
  const onOptions = useCallback((key: string, o: FieldOptions) => setRefOptions((all) => ({ ...all, [key]: o })), []);
  const fieldOptions = useMemo<Record<string, FieldOptions>>(() => ({ ...refOptions, ...pageOptions }), [refOptions, pageOptions]);
  const idKey = model.idKey ?? "id";
  const readable = useMemo(() => readableFields(model, can), [model, can]);
  const auth = useOptionalAuth();
  const colsKey = tenantUserKey(auth, `cols.${model.key}`);
  const viewsKey = tenantUserKey(auth, `views.${model.key}`);
  const client = auth?.api;
  const store = useMemo(
    () => viewStore ?? (client && companyId !== undefined
      ? createApiSavedViewStore({ client, model: model.key, companyId, legacyKey: viewsKey })
      : createLocalSavedViewStore(viewsKey)),
    [viewStore, client, companyId, model.key, viewsKey],
  );
  const errorMessage = useErrorMessage();
  const groupable = useMemo(() => groupableFields(model, can), [model, can]);
  const readableKeys = useMemo(() => new Set(readable.map((f) => f.key)), [readable]);
  /** Buang referensi ke field yang tak boleh dibaca/diurutkan/difilter (berubah sejak view disimpan). */
  const sanitize = (v: SavedView) => ({
    search: v.search,
    filters: Object.fromEntries(Object.entries(v.filters).filter(([k, x]) => !x.startsWith(UNREADABLE) && readableKeys.has(k) && readable.some((f) => f.key === k && f.filterable))),
    sort: v.sort && readable.some((f) => f.key === v.sort!.key && isSortable(f)) ? v.sort : null,
    columns: readable.map((f) => f.key).filter((k) => v.columns.includes(k)),
    groupBy: v.groupBy && groupable.some((f) => f.key === v.groupBy) ? v.groupBy : null,
  });
  const [visible, setVisible] = useState<string[]>(() => {
    const keys = readable.map((f) => f.key);
    return loadCols(colsKey, keys) ?? readable.filter((f) => f.listDefault !== false).map((f) => f.key);
  });
  const columns = readable.filter((f) => visible.includes(f.key));
  // Reference dari server tanpa daftar opsi tak bisa diisi manusia (nilai = id): tanpa kontrol filter.
  const filterable = readable.filter((f) => {
    const known = fieldOptions?.[f.key];
    return f.filterable && !(f.type === "reference" && f.filterOps && !known?.lookup && !known?.options.length);
  });
  const [picked, setPicked] = useState<Record<string, string>>({});

  const [search, setSearch] = useState("");
  const dSearch = useDebounced(search, debounceMs).trim();
  const [filters, setFilters] = useState<Record<string, string>>({});
  const dFilters = useDebounced(filters, debounceMs);
  const [sort, setSort] = useState<ListQuery["sort"]>(null);
  const [groupBy, setGroupBy] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [page, setPage] = useState(1);
  const maxSize = dataSource.maxPageSize ?? Infinity;
  const [chosenSize, setPageSize] = useState(initialSize);
  const pageSize = Math.min(chosenSize, maxSize);
  const pageSizes = (maxSize < 500 ? [50, 100, 200] : [50, 100, 500]).filter((n) => n <= maxSize);
  // Nilai filter reference yang tak ada di opsi (mis. view dari company lain) diabaikan.
  const effectiveFilters = Object.entries(dFilters).filter(([k, v]) => {
    const known = fieldOptions?.[k]?.options;
    return v && !v.startsWith(UNREADABLE) && (fieldOptions?.[k]?.lookup || !known?.length || known.some((o) => o.value === v));
  });
  const filtersKey = JSON.stringify(effectiveFilters);
  const filter = useMemo<ListFilter>(
    () => ({ search: dSearch, filters: Object.fromEntries(JSON.parse(filtersKey) as [string, string][]), sort, groupBy }),
    [dSearch, filtersKey, sort, groupBy],
  );
  // Tanpa group by: scroll virtual kontinu atas `total`. Dengan group by: pager.
  const paged = !!groupBy;
  const generation = useMemo(() => ({ dataSource, filter, pageSize, reloadKey, imports }), [dataSource, filter, pageSize, reloadKey, imports]);
  // Barisnya ikut disimpan: halaman yang sudah lewat dibuang dari memori.
  const [picks, setSelected] = useState<Map<string, Row>>(new Map());
  const selected = gone?.length ? new Map([...picks].filter(([id]) => !gone.includes(id))) : picks;
  const [cleared, setCleared] = useState(0);
  const [scrollTop, setScrollTop] = useState(0);
  const scroller = useRef<HTMLDivElement>(null);

  const visibleFirst = Math.max(0, Math.floor(scrollTop / ROW_H) - OVERSCAN);
  const visibleLast = Math.ceil((scrollTop + height) / ROW_H) + OVERSCAN;
  // Baris pertama diminta setelah saved view diketahui (atau gagal), agar default tidak memuat daftar dua kali.
  const [viewsLoaded, setViewsLoaded] = useState(false);
  const [ready, setReady] = useState(false);
  if (!ready && viewsLoaded && dSearch === search.trim() && dFilters === filters) setReady(true);
  const wanted = (s: PagesState, fresh: boolean): number[] => {
    if (!ready) return [];
    if (paged) return [page];
    const lastPage = Math.max(1, Math.ceil(s.total / pageSize));
    const clamp = (n: number) => Math.min(lastPage, Math.max(1, n));
    const from = clamp(Math.floor(visibleFirst / pageSize) + 1);
    const to = clamp(Math.floor((visibleLast - 1) / pageSize) + 1);
    const center = clamp(Math.floor(scrollTop / ROW_H / pageSize) + 1);
    const out = [center];
    for (let p = from; p <= to; p++) if (p !== center) out.push(p);
    // Halaman tetangga di-prefetch setelah total generasi ini diketahui.
    if (fresh) for (const p of [to + 1, from - 1]) if (p >= 1 && p <= lastPage) out.push(p);
    return out;
  };
  const { view, fresh, retry } = useListPages(dataSource, filter, pageSize, generation, wanted);

  const current = paged ? view.pages.get(page) : undefined;
  const loadedRows = useMemo(
    () => (paged ? (current?.rows ?? []) : [...view.pages.entries()].sort((a, b) => a[0] - b[0]).flatMap(([, p]) => p.rows)),
    [paged, current, view.pages],
  );
  useEffect(() => {
    if (fresh) onRows?.(loadedRows);
  }, [fresh, loadedRows, onRows]);
  // Halaman pertama generasi ini gagal: tak ada yang bisa ditampilkan.
  const fatal = fresh && view.failed.size > 0 && view.pages.size === 0;
  const forbidden = [...view.failed.values()].some(isForbidden);
  const total = fatal ? 0 : view.total;
  const loading = !fresh || (paged ? !current && !view.failed.has(page) : view.pages.size === 0 && !fatal);
  const busy = loading || (!paged && wanted(view, fresh).some((p) => !view.pages.has(p) && !view.failed.has(p)));

  const resetScroll = () => {
    setScrollTop(0);
    if (scroller.current) scroller.current.scrollTop = 0;
  };
  /** Pengguna sudah mengatur daftar sendiri: default yang datang terlambat tidak menimpanya. */
  const touched = useRef(false);
  const toFirst = () => { touched.current = true; setPage(1); resetScroll(); };

  const chooseCols = (key: string, on: boolean) => {
    const next = readable.map((f) => f.key).filter((k) => (k === key ? on : visible.includes(k)));
    touched.current = true;
    setVisible(next);
    safeSet(colsKey, JSON.stringify(next));
  };
  const changeGroup = (key: string | null) => { setGroupBy(key); setCollapsed(new Set()); toFirst(); };
  const toggleGroup = (key: string) =>
    setCollapsed((c) => { const n = new Set(c); if (n.has(key)) n.delete(key); else n.add(key); return n; });

  // Saved views.
  const [views, setViews] = useState<SavedView[]>([]);
  const [viewName, setViewName] = useState("");
  const [viewErr, setViewErr] = useState<"required" | "tooLong" | "duplicate" | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [viewBusy, setViewBusy] = useState(false);
  /** Jawaban daftar yang lebih lama tidak menimpa yang lebih baru. */
  const viewsSeq = useRef(0);
  const applyView = (v: SavedView) => {
    const x = sanitize(v);
    setSearch(x.search); setFilters(x.filters); setSort(x.sort); setVisible(x.columns);
    setGroupBy(x.groupBy); setCollapsed(new Set()); toFirst();
  };
  const refreshViews = async () => {
    const seq = ++viewsSeq.current;
    try {
      const list = await store.list();
      if (seq !== viewsSeq.current) return;
      setViews(list);
      setLoadError(null);
      // Default hanya dipakai saat daftar pertama kali dibuka.
      const d = list.find((v) => v.isDefault);
      if (d && !viewsLoaded && !touched.current) applyView(d);
    } catch (e) {
      if (seq !== viewsSeq.current) return;
      setLoadError(e);
    }
    setViewsLoaded(true);
  };
  const loadViews = useEffectEvent(refreshViews);
  useEffect(() => {
    void Promise.resolve().then(() => loadViews());
  }, [store]);
  /** Ubah di penyimpanan lalu muat ulang (server juga mengubah default lain). */
  const changeViews = async (change: () => Promise<void>): Promise<boolean> => {
    setViewBusy(true);
    setActionError(null);
    let ok = true;
    try {
      await change();
    } catch (e) {
      ok = false;
      setActionError(e);
    }
    await refreshViews();
    setViewBusy(false);
    return ok;
  };
  const saveView = async () => {
    if (viewBusy) return;
    const err = validateViewName(viewName, views);
    setViewErr(err);
    if (err) return;
    const view = { name: viewName.trim(), ...sanitize({ name: "", search, filters, sort, columns: visible, groupBy }) };
    if (await changeViews(() => store.save(view))) setViewName("");
  };
  const toggleSort = (key: string) => {
    setSort((s) => (!s || s.key !== key ? { key, dir: "asc" } : s.dir === "asc" ? { key, dir: "desc" } : null));
    toFirst();
  };

  // Header hanya untuk hasil yang memang diminta dengan groupBy ini (hindari header di data basi saat loading).
  const groupField = groupBy && view.groupBy === groupBy ? readable.find((f) => f.key === groupBy) : undefined;
  const cellText = (f: FieldMeta, r: Row): string => {
    // Relasi dari API: `ref.labelField` milik model target, bukan kolom baris ini.
    const known = fieldOptions?.[f.key] ?? (isRef(f) && companyId !== undefined ? { options: [] } : undefined);
    if (!known) return formatCell(f, r, t, locale, timeZone);
    const v = r[f.key] === null || r[f.key] === undefined ? "" : String(r[f.key]);
    return known.options.find((o) => o.value === v)?.label ?? (r[`${f.key}_label`] as string | undefined) ?? shortId(v);
  };
  // Mode pager: item virtual = baris + header grup; baris grup yang di-collapse dilewati.
  const items: Item[] = [];
  if (paged && !fatal) {
    const info = new Map((current?.groups ?? []).map((g) => [g.key, g]));
    let cur: string | undefined;
    for (const row of loadedRows) {
      if (groupField) {
        const key = String(row[groupField.key] ?? "");
        if (key !== cur) {
          cur = key;
          const text = key === "" ? t("records.group.none") : cellText(groupField, row);
          items.push({ kind: "group", key, label: text, count: info.get(key)?.count ?? 0, collapsed: collapsed.has(key) });
        }
        if (collapsed.has(key)) continue;
      }
      items.push({ kind: "row", row });
    }
  }
  const count = paged ? items.length : total;
  const first = Math.min(visibleFirst, Math.max(0, count - 1));
  const last = Math.min(count, visibleLast);
  const slice: Item[] = [];
  for (let i = first; i < last; i++) {
    if (paged) {
      slice.push(items[i]!);
      continue;
    }
    const n = Math.floor(i / view.pageSize) + 1;
    const row = view.pages.get(n)?.rows[i % view.pageSize];
    slice.push(row ? { kind: "row", row } : { kind: "pending", failed: view.failed.has(n) });
  }
  const ids = loadedRows.map((r) => String(r[idKey]));
  const allLoaded = ids.length > 0 && ids.every((i) => selected.has(i));
  const select = (change: (next: Map<string, Row>) => void) => setSelected((s) => { const n = new Map(s); change(n); return n; });
  const toggleRow = (id: string, row: Row, on: boolean) =>
    select((n) => { if (on) n.set(id, row); else n.delete(id); });
  const toggleLoaded = (on: boolean) =>
    select((n) => loadedRows.forEach((r) => (on ? n.set(String(r[idKey]), r) : n.delete(String(r[idKey])))));
  // Versi terbaru bila barisnya sedang dimuat.
  const chosen = () => { const now = new Map(loadedRows.map((r) => [String(r[idKey]), r])); return [...selected].map(([id, r]) => now.get(id) ?? r); };
  const choose = (rows: Row[]) => {
    setSelected(new Map(rows.map((r) => [String(r[idKey]), r])));
    if (rows.length === 0) setCleared((n) => n + 1);
  };
  // Tombol yang baru dipakai ikut hilang bersama bilah pilihan: fokus pindah ke daftar.
  useEffect(() => {
    if (cleared) scroller.current?.focus();
  }, [cleared]);

  const pages = Math.max(1, Math.ceil(total / pageSize));
  const label = (f: FieldMeta) => labelText(f, t, locale);
  const exported = columns.filter((f) => f.exportable !== false).map((f) => f.key);
  const colSpan = columns.length + (selectable ? 1 : 0) + (rowActions ? 1 : 0);
  const filtering = filter.search !== "" || Object.keys(filter.filters).length > 0;

  return (
    <div className="space-y-3">
      {companyId !== undefined && readable.filter((f) => isRef(f) && !pageOptions?.[f.key] && (f.filterable || visible.includes(f.key))).map((f) => (
        <ApiRef key={f.key} field={f} companyId={companyId} onOptions={onOptions}
          ids={[
            ...(visible.includes(f.key) ? loadedRows.flatMap((r) => (r[f.key] && !r[`${f.key}_label`] ? [String(r[f.key])] : [])) : []),
            ...(filters[f.key] && !picked[f.key] ? [filters[f.key]!] : []),
          ]} />
      ))}
      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-48 flex-1">
          <label htmlFor={`${model.key}-q`} className="mb-1 block">{messages?.search ?? t("common.search")}</label>
          <Input id={`${model.key}-q`} type="search" maxLength={100} autoComplete="off" value={search} placeholder={t("common.search")}
            onChange={(e) => { setSearch(e.target.value); toFirst(); }} />
        </div>
        {filterable.map((f) => {
          const known = fieldOptions?.[f.key];
          const fid = `${model.key}-f-${f.key}`;
          const change = (e: { target: { value: string } }) => { setFilters({ ...filters, [f.key]: e.target.value }); toFirst(); };
          return (
            <div key={f.key}>
              <label htmlFor={fid} className="mb-1 block">{known?.filterLabel ?? label(f)}</label>
              {known?.lookup ? (
                <Lookup id={fid} source={known.lookup} value={filters[f.key] ?? ""}
                  label={filters[f.key] ? (known.options.find((o) => o.value === filters[f.key])?.label ?? picked[f.key] ?? shortId(filters[f.key]!)) : ""}
                  onChange={(v, text) => { setPicked((p) => ({ ...p, [f.key]: text })); change({ target: { value: v } }); }} />
              ) : known || f.type === "select" || f.type === "boolean" ? (
                <Select id={fid} value={filters[f.key] ?? ""} onChange={change}>
                  <option value="">{known?.allLabel ?? t("records.filter.all")}</option>
                  {known
                    ? known.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)
                    : f.type === "boolean"
                      ? [["true", "common.yes"], ["false", "common.no"]].map(([v, k]) => <option key={v} value={v}>{t(k!)}</option>)
                      : f.options?.map((o) => <option key={o.value} value={o.value}>{labelText(o, t, locale)}</option>)}
                </Select>
              ) : isNumeric(f) ? (
                <NumberInput id={fid} selfError value={filters[f.key] ?? ""}
                  onChange={(v) => change({ target: { value: v } })} />
              ) : (
                <Input id={fid} type={f.type === "date" ? "date" : undefined} value={filters[f.key] ?? ""} onChange={change}
                  placeholder={f.type === "text" && f.filterOps && !f.filterOps.includes("contains") ? t("records.filter.exact") : undefined} />
              )}
            </div>
          );
        })}
        {groupable.length > 0 && (
          <div>
            <label htmlFor={`${model.key}-g`} className="mb-1 block">{t("records.groupBy")}</label>
            <Select id={`${model.key}-g`} value={groupBy ?? ""} onChange={(e) => changeGroup(e.target.value || null)}>
              <option value="">{t("records.group.off")}</option>
              {groupable.map((f) => <option key={f.key} value={f.key}>{label(f)}</option>)}
            </Select>
          </div>
        )}
        <details className="relative">
          <summary className="inline-flex h-ctl cursor-pointer items-center rounded-md border border-border bg-surface px-3">
            {t("records.views")}
          </summary>
          <div className="absolute right-0 z-20 mt-1 w-72 space-y-2 rounded-md border border-border bg-surface p-3 shadow-md">
            {!viewsLoaded ? <p role="status" className="text-muted">{t("page.loading")}</p>
              : loadError ? (
                <div role="alert" className="flex flex-wrap items-center gap-2 text-danger">
                  {errorMessage(loadError)}
                  <Button variant="secondary" onClick={() => void refreshViews()}>{t("org.retry")}</Button>
                </div>
              ) : views.length === 0 ? <p className="text-muted">{t("records.views.empty")}</p> : (
              <ul className="space-y-1" aria-label={t("records.views")}>
                {views.map((v) => (
                  <li key={v.id ?? v.name} className="flex flex-wrap items-center gap-1">
                    <Button variant="ghost" onClick={() => applyView(v)} aria-label={t("records.views.apply", { name: v.name })}>
                      {v.name}{v.isDefault ? ` (${t("records.views.default")})` : ""}
                    </Button>
                    <Button variant="ghost" aria-pressed={!!v.isDefault} disabled={viewBusy}
                      aria-label={t("records.views.setDefault", { name: v.name })}
                      onClick={() => void changeViews(() => store.setDefault(v, !v.isDefault))}>
                      {t("records.views.default")}
                    </Button>
                    <Button variant="ghost" disabled={viewBusy} aria-label={t("records.views.delete", { name: v.name })}
                      onClick={() => void changeViews(() => store.remove(v))}>
                      {t("records.views.remove")}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            {actionError !== null && <p role="alert" className="text-danger">{errorMessage(actionError)}</p>}
            <div>
              <label htmlFor={`${model.key}-vn`} className="mb-1 block">{t("records.views.name")}</label>
              <Input id={`${model.key}-vn`} value={viewName} aria-invalid={viewErr ? true : undefined}
                aria-describedby={viewErr ? `${model.key}-vn-err` : undefined}
                onChange={(e) => { setViewName(e.target.value); setViewErr(null); }}
                onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void saveView(); } }} />
              {viewErr && (
                <p id={`${model.key}-vn-err`} role="alert" className="mt-1 text-danger">
                  {t(`records.views.err.${viewErr}`, { max: VIEW_NAME_MAX })}
                </p>
              )}
            </div>
            <Button variant="primary" disabled={viewBusy} onClick={() => void saveView()}>{t("records.views.save")}</Button>
          </div>
        </details>
        <details className="relative">
          <summary className="inline-flex h-ctl cursor-pointer items-center rounded-md border border-border bg-surface px-3">
            {t("records.columns")}
          </summary>
          <fieldset className="absolute right-0 z-20 mt-1 min-w-48 rounded-md border border-border bg-surface p-3 shadow-md">
            <legend className="sr-only">{t("records.columns")}</legend>
            {readable.map((f) => (
              <label key={f.key} className="flex items-center gap-2 py-1">
                <input type="checkbox" checked={visible.includes(f.key)} onChange={(e) => chooseCols(f.key, e.target.checked)} />
                {label(f)}
              </label>
            ))}
          </fieldset>
        </details>
        {!dataSource.exportFile ? (
          <Button disabled title={t("records.soon")}>{t("records.import")}</Button>
        ) : dataSource.importer && <Button onClick={() => setImporting(true)}>{t("records.import")}</Button>}
        {!dataSource.exportFile ? (
          <Button disabled title={t("records.soon")}>{t("records.export")}</Button>
        ) : model.actions?.export && exported.length > 0 && (
          <ExportMenu omitted={columns.filter((f) => f.exportable === false).map(label)}
            run={(format) => dataSource.exportFile!({ ...filter, page: 1, pageSize }, exported, format)} />
        )}
        {onCreate && <Button variant="primary" onClick={onCreate}>{t("records.new")}</Button>}
      </div>

      {importing && dataSource.importer && (
        <Suspense fallback={<p role="status">{t("page.loading")}</p>}>
          <ImportDialog source={dataSource.importer} title={t(model.pluralLabelKey)} onClose={() => setImporting(false)}
            onImported={() => { setImports((n) => n + 1); onImported?.(); }} />
        </Suspense>
      )}

      {selected.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-md bg-surface-2 px-3 py-2" role="region" aria-label={t("records.bulk")}>
          <span>{t("records.selected", { count: selected.size })}</span>
          {bulkActions?.(chosen(), choose)}
          <Button variant="ghost" onClick={() => choose([])}>{t("records.clear")}</Button>
        </div>
      )}

      <div ref={scroller} className="overflow-auto rounded-lg border border-border" style={{ height }}
        tabIndex={0} role="region" aria-label={t(model.pluralLabelKey)}
        onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}>
        <table className="w-full border-collapse text-left" aria-busy={busy}
          aria-rowcount={view.totalExact || paged ? count + 1 : -1}>
          <thead className="sticky top-0 z-10 bg-surface-2">
            <tr>
              {selectable && (
                <th scope="col" className="w-10 border-b border-border px-cell-x">
                  <input type="checkbox" aria-label={t(paged ? "records.selectPage" : "records.selectLoaded")} checked={allLoaded}
                    onChange={(e) => toggleLoaded(e.target.checked)} />
                </th>
              )}
              {columns.map((f) => (
                <th key={f.key} scope="col" className={`whitespace-nowrap border-b border-border px-cell-x py-cell-y font-semibold ${isNumeric(f) ? "text-right" : ""}`}
                  aria-sort={sort?.key === f.key ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}>
                  {isSortable(f) ? (
                    <button type="button" className="font-semibold" onClick={() => toggleSort(f.key)}>
                      {label(f)}{sort?.key === f.key ? (sort.dir === "asc" ? " ▲" : " ▼") : ""}
                    </button>
                  ) : label(f)}
                </th>
              ))}
              {rowActions && <th scope="col" className="border-b border-border px-cell-x py-cell-y font-semibold">{t("org.col.actions")}</th>}
            </tr>
          </thead>
          <tbody>
            {first > 0 && <tr aria-hidden="true" style={{ height: first * ROW_H }}><td colSpan={colSpan} /></tr>}
            {slice.map((it, i) => {
              if (it.kind === "pending") {
                return (
                  <tr key={`p:${first + i}`} aria-rowindex={first + i + 2} style={{ height: ROW_H }} data-testid="pending-row">
                    <td colSpan={colSpan} className="border-b border-border px-cell-x text-muted">
                      {t(it.failed ? "records.rowFailed" : "page.loading")}
                    </td>
                  </tr>
                );
              }
              if (it.kind === "group") {
                return (
                  <tr key={`g:${it.key}`} aria-rowindex={first + i + 2} style={{ height: ROW_H }} data-testid="group" className="bg-surface-2">
                    <td colSpan={colSpan} className="border-b border-border px-cell-x">
                      <button type="button" aria-expanded={!it.collapsed} className="font-semibold"
                        onClick={() => toggleGroup(it.key)}>
                        <span aria-hidden="true">{it.collapsed ? "▸ " : "▾ "}</span>
                        {t("records.group.header", { label: it.label, count: it.count })}
                      </button>
                    </td>
                  </tr>
                );
              }
              const r = it.row;
              const id = String(r[idKey]);
              return (
                <tr key={id} aria-rowindex={first + i + 2} style={{ height: ROW_H }} data-testid="row"
                  className={selected.has(id) ? "bg-surface-2" : "hover:bg-surface-2"}>
                  {selectable && (
                    <td className="border-b border-border px-cell-x">
                      <input type="checkbox" aria-label={t("records.selectRow", { id: rowTitle(model, r) })} checked={selected.has(id)}
                        onChange={(e) => toggleRow(id, r, e.target.checked)} />
                    </td>
                  )}
                  {columns.map((f, ci) => {
                    const text = cellText(f, r) || "—";
                    const isStatus = model.workflow?.field === f.key;
                    const st = isStatus ? model.workflow?.states.find((s) => s.value === r[f.key]) : undefined;
                    return (
                      <td key={f.key} className={`truncate border-b border-border px-cell-x ${isNumeric(f) ? "text-right tabular-nums" : ""}`}>
                        {st ? <Badge tone={st.tone}>{t(st.labelKey)}</Badge>
                          : ci === 0 && onOpen ? <button type="button" className="text-primary underline" onClick={() => onOpen(r)}>{text}</button>
                          : text}
                      </td>
                    );
                  })}
                  {rowActions && <td className="whitespace-nowrap border-b border-border px-cell-x">{rowActions(r)}</td>}
                </tr>
              );
            })}
            {last < count && <tr aria-hidden="true" style={{ height: (count - last) * ROW_H }}><td colSpan={colSpan} /></tr>}
          </tbody>
        </table>
        {loading && total === 0 && !fatal && <p role="status" className="p-6 text-center text-muted">{t("page.loading")}</p>}
        {!loading && !fatal && total === 0 && (
          <p role="status" className="p-6 text-center text-muted">
            {(filtering ? messages?.emptyFiltered : messages?.empty) ?? t("records.empty")}
          </p>
        )}
        {fatal && forbidden && <p role="alert" className="p-6 text-center text-danger">{messages?.forbidden ?? t("records.forbidden")}</p>}
        {fatal && !forbidden && (
          <div role="alert" className="flex items-center justify-center gap-2 p-6 text-danger">
            {messages?.error ?? t("errors.generic")}
            <Button variant="secondary" onClick={retry}>{t("org.retry")}</Button>
          </div>
        )}
      </div>

      {fresh && !fatal && view.failed.size > 0 && (
        <div role="alert" className="flex items-center gap-2 text-danger">
          {t("records.loadFailed")}
          <Button variant="secondary" onClick={retry}>{t("org.retry")}</Button>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <span aria-live="polite">{t(view.totalExact ? "records.total" : "records.totalMore", { count: total })}</span>
        {paged && (
          <div className="flex items-center gap-2">
            <label htmlFor={`${model.key}-ps`} className="sr-only">{t("records.pageSize")}</label>
            <Select id={`${model.key}-ps`} className="w-24" value={pageSize}
              onChange={(e) => { setPageSize(Number(e.target.value)); toFirst(); }}>
              {pageSizes.map((n) => <option key={n} value={n}>{n}</option>)}
            </Select>
            <Button disabled={page <= 1} onClick={() => { setPage(page - 1); resetScroll(); }}>{t("records.prev")}</Button>
            <span>{t("records.page", { page, pages })}</span>
            <Button disabled={page >= pages} onClick={() => { setPage(page + 1); resetScroll(); }}>{t("records.next")}</Button>
          </div>
        )}
      </div>
    </div>
  );
}
