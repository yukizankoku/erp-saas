import { useCallback, useEffect, useRef, useState } from "react";

import type { GroupInfo, ListDataSource, ListQuery } from "./datasource";
import type { Row } from "./meta";

/** Halaman data yang boleh tinggal di memori. */
export const MAX_PAGES_IN_MEMORY = 10;
const MAX_INFLIGHT = 3;
/** Jeda sebelum mengambil halaman akibat scroll: posisi yang hanya dilewati tidak diminta. */
const SETTLE_MS = 60;

export type ListFilter = Omit<ListQuery, "page" | "pageSize">;

export interface PagesState {
  generation: object | null;
  source: ListDataSource | null;
  groupBy: string | null;
  pageSize: number;
  pages: Map<number, { rows: Row[]; groups?: GroupInfo[] }>;
  failed: Map<number, unknown>;
  total: number;
  totalExact: boolean;
}

const EMPTY: PagesState = {
  generation: null, source: null, groupBy: null, pageSize: 1, pages: new Map(), failed: new Map(), total: 0, totalExact: true,
};

/**
 * Cache halaman untuk satu "generasi" (sumber + pencarian/filter/urutan + ukuran + reload).
 * `wanted` urut dari yang terpenting; `wanted[0]` = pusat untuk membuang halaman terjauh.
 * Respons generasi lama dibuang. Data lama (sumber sama) tetap tampil sampai yang baru tiba.
 */
export function useListPages(
  source: ListDataSource, filter: ListFilter, pageSize: number, generation: object, wanted: (s: PagesState, fresh: boolean) => number[],
) {
  const [state, setState] = useState<PagesState>(EMPTY);
  const fresh = state.generation === generation;
  const view = state.source === source ? state : EMPTY;
  const pages = wanted(view, fresh);
  const wantedKey = pages.join(",");
  const center = useRef(1);
  const latest = useRef(generation);
  const inflight = useRef<{ generation: object; page: number }[]>([]);
  const [settled, setSettled] = useState(0);

  useEffect(() => {
    latest.current = generation;
    const order = wantedKey ? wantedKey.split(",").map(Number) : [];
    center.current = order[0] ?? 1;
    const run = () => {
      const busy = inflight.current.filter((r) => r.generation === generation);
      const missing = order.filter(
        (p) => !(fresh && (state.pages.has(p) || state.failed.has(p))) && !busy.some((r) => r.page === p),
      );
      for (const page of missing.slice(0, Math.max(0, MAX_INFLIGHT - busy.length))) {
        const request = { generation, page };
        inflight.current.push(request);
        const settle = (update: (s: PagesState) => PagesState) => {
          inflight.current = inflight.current.filter((r) => r !== request);
          if (latest.current !== generation) return setSettled((n) => n + 1);
          setState((s) =>
            update(s.generation === generation ? s : { ...EMPTY, generation, source, groupBy: filter.groupBy ?? null, pageSize }),
          );
        };
        source.fetchPage({ ...filter, page, pageSize }).then(
          (res) =>
            settle((s) => {
              const next = new Map(s.pages).set(page, { rows: res.rows, groups: res.groups });
              while (next.size > MAX_PAGES_IN_MEMORY) {
                const far = [...next.keys()].reduce((a, b) => (Math.abs(b - center.current) > Math.abs(a - center.current) ? b : a));
                next.delete(far);
              }
              return { ...s, pages: next, total: res.total, totalExact: res.totalExact !== false };
            }),
          (error: unknown) => settle((s) => ({ ...s, failed: new Map(s.failed).set(page, error) })),
        );
      }
    };
    if (!fresh || state.pages.size === 0) {
      run();
      return;
    }
    const id = setTimeout(run, SETTLE_MS);
    return () => clearTimeout(id);
  }, [source, filter, pageSize, generation, wantedKey, state, fresh, settled]);

  const retry = useCallback(() => setState((s) => ({ ...s, failed: new Map() })), []);
  return { view, fresh, retry };
}
