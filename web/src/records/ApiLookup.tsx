import { Input } from "@erp/ui";
import { useEffect, useMemo, useState } from "react";

import { useAuth } from "../auth/AuthProvider";
import { createApiLookupSource } from "./api";
import type { ApiLookupSource } from "./api";
import { Lookup } from "./Lookup";
import type { LookupProps } from "./Lookup";
import { shortId } from "./meta";
import { useModelMeta } from "./useModelMeta";

/** Sumber lookup model target; `null` selama memuat atau bila user tak berhak `view` (meta 404/403). */
export function useApiLookupSource(target: string, companyId: string): ApiLookupSource | null {
  const { api: client } = useAuth();
  const { meta } = useModelMeta(target, companyId);
  return useMemo(() => (meta?.endpoints?.base ? createApiLookupSource({ client, meta, companyId }) : null), [client, meta, companyId]);
}

const PRELOAD = 200;
/** Tetap identitasnya: array baru tiap render akan memicu efek pemanggil tanpa henti. */
const NONE: { value: string; label: string }[] = [];
const PARALLEL = 4;

/** Label untuk id yang tampil di list: satu halaman awal, sisanya diambil per id (bukan semua record). */
export function useRefLabels(source: ApiLookupSource | null, ids: string[]): { value: string; label: string }[] {
  const [options, setOptions] = useState<{ value: string; label: string }[]>([]);
  const cache = useMemo(() => {
    const map = new Map<string, string>();
    const first = source?.search("", PRELOAD).then((items) => items.forEach((i) => map.set(i.id, i.label))).catch(() => {});
    return { map, first };
  }, [source]);
  const wanted = [...new Set(ids)].sort().join(",");

  useEffect(() => {
    if (!source) return;
    let live = true;
    void (async () => {
      await cache.first;
      const missing = wanted.split(",").filter((id) => id && !cache.map.has(id));
      for (let i = 0; i < missing.length && live; i += PARALLEL) {
        await Promise.all(
          missing.slice(i, i + PARALLEL).map((id) =>
            source.resolve(id).then((it) => cache.map.set(id, it.label), () => cache.map.set(id, shortId(id))),
          ),
        );
      }
      if (live) setOptions([...cache.map].map(([value, label]) => ({ value, label })));
    })();
    return () => {
      live = false;
    };
  }, [source, cache, wanted]);

  return source ? options : NONE;
}

export type ApiLookupProps = Omit<LookupProps, "source" | "label"> & {
  target: string;
  companyId: string;
  /** Label dari baris induk (`<field>_label`); dipakai bila target tak boleh dilihat. */
  rowLabel?: string | null;
};

/** Lookup generik ke model target. Tanpa izin `view`: read-only dengan label dari baris induk. */
export function ApiLookup({ target, companyId, rowLabel, ...props }: ApiLookupProps) {
  const source = useApiLookupSource(target, companyId);
  const [known, setKnown] = useState<{ id: string; label: string } | null>(null);
  const { value } = props;
  const label = !value ? "" : known?.id === value ? known.label : (rowLabel ?? "");

  useEffect(() => {
    if (!source || !value || label) return;
    let live = true;
    source.resolve(value).then(
      (it) => live && setKnown(it),
      () => live && setKnown({ id: value, label: shortId(value) }),
    );
    return () => {
      live = false;
    };
  }, [source, value, label]);

  const shown = label || shortId(value);
  if (!source) {
    return <Input id={props.id} value={shown} readOnly disabled aria-describedby={props["aria-describedby"]} />;
  }
  return (
    <Lookup
      {...props}
      source={source}
      label={shown}
      onChange={(id, text) => {
        setKnown({ id, label: text });
        props.onChange(id, text);
      }}
    />
  );
}
