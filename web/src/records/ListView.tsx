import { Badge, Button, Input, Select } from "@erp/ui";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useI18n } from "../i18n-context";
import type { ListDataSource, ListQuery } from "./datasource";
import { formatValue, isNumeric } from "./format";
import { readableFields, safeGet, safeSet } from "./meta";
import type { Can, FieldMeta, ModelMeta, Row } from "./meta";

const ROW_H = 40;
const OVERSCAN = 5;
const PAGE_SIZES = [50, 100, 500];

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
  /** Slot aksi massal; menerima id baris terpilih. */
  bulkActions?: (selectedIds: string[]) => ReactNode;
  /** Tinggi viewport baris (px). */
  height?: number;
  pageSize?: number;
  debounceMs?: number;
}

export function ListView({
  model, dataSource, can, onOpen, onCreate, bulkActions, height = 400, pageSize: initialSize = 100, debounceMs = 300,
}: ListViewProps) {
  const { t, locale } = useI18n();
  const idKey = model.idKey ?? "id";
  const readable = useMemo(() => readableFields(model, can), [model, can]);
  const colsKey = `erp.cols.${model.key}`;
  const [visible, setVisible] = useState<string[]>(() => {
    const keys = readable.map((f) => f.key);
    return loadCols(colsKey, keys) ?? readable.filter((f) => f.listDefault !== false).map((f) => f.key);
  });
  const columns = readable.filter((f) => visible.includes(f.key));
  const filterable = readable.filter((f) => f.filterable);

  const [search, setSearch] = useState("");
  const dSearch = useDebounced(search, debounceMs);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const dFilters = useDebounced(filters, debounceMs);
  const [sort, setSort] = useState<ListQuery["sort"]>(null);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(initialSize);
  const query = useMemo<ListQuery>(
    () => ({ page, pageSize, search: dSearch, filters: dFilters, sort }),
    [page, pageSize, dSearch, dFilters, sort],
  );
  // Hasil terakhir + query pemiliknya; "loading" diturunkan (tanpa setState sinkron di effect).
  const [result, setResult] = useState<{ q: ListQuery; rows: Row[]; total: number; error: boolean } | null>(null);
  const data = result ?? { rows: [], total: 0 };
  const state = !result || result.q !== query ? "loading" : result.error ? "error" : "ready";
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [scrollTop, setScrollTop] = useState(0);
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    dataSource
      .fetchPage(query)
      .then((p) => { if (live) setResult({ q: query, ...p, error: false }); })
      .catch(() => { if (live) setResult({ q: query, rows: [], total: 0, error: true }); });
    return () => { live = false; };
  }, [dataSource, query]);

  const resetScroll = () => {
    setScrollTop(0);
    if (scroller.current) scroller.current.scrollTop = 0;
  };
  const toFirst = () => { setPage(1); resetScroll(); };

  const chooseCols = (key: string, on: boolean) => {
    const next = readable.map((f) => f.key).filter((k) => (k === key ? on : visible.includes(k)));
    setVisible(next);
    safeSet(colsKey, JSON.stringify(next));
  };
  const toggleSort = (key: string) => {
    setSort((s) => (!s || s.key !== key ? { key, dir: "asc" } : s.dir === "asc" ? { key, dir: "desc" } : null));
    toFirst();
  };

  const rows = data.rows;
  const first = Math.max(0, Math.floor(scrollTop / ROW_H) - OVERSCAN);
  const last = Math.min(rows.length, Math.ceil((scrollTop + height) / ROW_H) + OVERSCAN);
  const slice = rows.slice(first, last);
  const ids = rows.map((r) => String(r[idKey]));
  const allOnPage = ids.length > 0 && ids.every((i) => selected.has(i));
  const toggleRow = (id: string, on: boolean) =>
    setSelected((s) => { const n = new Set(s); if (on) n.add(id); else n.delete(id); return n; });
  const togglePage = (on: boolean) =>
    setSelected((s) => { const n = new Set(s); ids.forEach((i) => (on ? n.add(i) : n.delete(i))); return n; });

  const pages = Math.max(1, Math.ceil(data.total / pageSize));
  const label = (f: FieldMeta) => t(f.labelKey);
  const colSpan = columns.length + 1;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-48 flex-1">
          <label htmlFor={`${model.key}-q`} className="mb-1 block">{t("common.search")}</label>
          <Input id={`${model.key}-q`} type="search" value={search} placeholder={t("common.search")}
            onChange={(e) => { setSearch(e.target.value); toFirst(); }} />
        </div>
        {filterable.map((f) => (
          <div key={f.key}>
            <label htmlFor={`${model.key}-f-${f.key}`} className="mb-1 block">{label(f)}</label>
            {f.type === "select" || f.type === "boolean" ? (
              <Select id={`${model.key}-f-${f.key}`} value={filters[f.key] ?? ""}
                onChange={(e) => { setFilters({ ...filters, [f.key]: e.target.value }); toFirst(); }}>
                <option value="">{t("records.filter.all")}</option>
                {f.type === "boolean"
                  ? [["true", "common.yes"], ["false", "common.no"]].map(([v, k]) => <option key={v} value={v}>{t(k!)}</option>)
                  : f.options?.map((o) => <option key={o.value} value={o.value}>{t(o.labelKey)}</option>)}
              </Select>
            ) : (
              <Input id={`${model.key}-f-${f.key}`} value={filters[f.key] ?? ""}
                onChange={(e) => { setFilters({ ...filters, [f.key]: e.target.value }); toFirst(); }} />
            )}
          </div>
        ))}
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
        <Button disabled title={t("records.soon")}>{t("records.import")}</Button>
        <Button disabled title={t("records.soon")}>{t("records.export")}</Button>
        {onCreate && <Button variant="primary" onClick={onCreate}>{t("records.new")}</Button>}
      </div>

      {selected.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-md bg-surface-2 px-3 py-2" role="region" aria-label={t("records.bulk")}>
          <span>{t("records.selected", { count: selected.size })}</span>
          {bulkActions?.([...selected])}
          <Button variant="ghost" onClick={() => setSelected(new Set())}>{t("records.clear")}</Button>
        </div>
      )}

      <div ref={scroller} className="overflow-auto rounded-lg border border-border" style={{ height }}
        tabIndex={0} role="region" aria-label={t(model.pluralLabelKey)}
        onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}>
        <table className="w-full border-collapse text-left" aria-rowcount={rows.length + 1} aria-busy={state === "loading"}>
          <thead className="sticky top-0 z-10 bg-surface-2">
            <tr>
              <th scope="col" className="w-10 border-b border-border px-cell-x">
                <input type="checkbox" aria-label={t("records.selectPage")} checked={allOnPage}
                  onChange={(e) => togglePage(e.target.checked)} />
              </th>
              {columns.map((f) => (
                <th key={f.key} scope="col" className={`whitespace-nowrap border-b border-border px-cell-x py-cell-y font-semibold ${isNumeric(f) ? "text-right" : ""}`}
                  aria-sort={sort?.key === f.key ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}>
                  <button type="button" className="font-semibold" onClick={() => toggleSort(f.key)}>
                    {label(f)}{sort?.key === f.key ? (sort.dir === "asc" ? " ▲" : " ▼") : ""}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {first > 0 && <tr aria-hidden="true" style={{ height: first * ROW_H }}><td colSpan={colSpan} /></tr>}
            {slice.map((r, i) => {
              const id = String(r[idKey]);
              return (
                <tr key={id} aria-rowindex={first + i + 2} style={{ height: ROW_H }} data-testid="row"
                  className={selected.has(id) ? "bg-surface-2" : "hover:bg-surface-2"}>
                  <td className="border-b border-border px-cell-x">
                    <input type="checkbox" aria-label={t("records.selectRow", { id })} checked={selected.has(id)}
                      onChange={(e) => toggleRow(id, e.target.checked)} />
                  </td>
                  {columns.map((f, ci) => {
                    const text = formatValue(f, r[f.key], t, locale);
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
                </tr>
              );
            })}
            {last < rows.length && <tr aria-hidden="true" style={{ height: (rows.length - last) * ROW_H }}><td colSpan={colSpan} /></tr>}
          </tbody>
        </table>
        {state === "ready" && rows.length === 0 && <p className="p-6 text-center text-muted">{t("records.empty")}</p>}
        {state === "error" && <p role="alert" className="p-6 text-center text-danger">{t("errors.generic")}</p>}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <span aria-live="polite">{t("records.total", { count: data.total })}</span>
        <div className="flex items-center gap-2">
          <label htmlFor={`${model.key}-ps`} className="sr-only">{t("records.pageSize")}</label>
          <Select id={`${model.key}-ps`} className="w-24" value={pageSize}
            onChange={(e) => { setPageSize(Number(e.target.value)); toFirst(); }}>
            {PAGE_SIZES.map((n) => <option key={n} value={n}>{n}</option>)}
          </Select>
          <Button disabled={page <= 1} onClick={() => { setPage(page - 1); resetScroll(); }}>{t("records.prev")}</Button>
          <span>{t("records.page", { page, pages })}</span>
          <Button disabled={page >= pages} onClick={() => { setPage(page + 1); resetScroll(); }}>{t("records.next")}</Button>
        </div>
      </div>
    </div>
  );
}
