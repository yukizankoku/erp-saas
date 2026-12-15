import { useCallback, useState } from "react";

const KEY = "erp.favorites";

function load(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

export function useFavorites() {
  const [favorites, setFavorites] = useState<string[]>(load);
  const toggle = useCallback((key: string) => {
    setFavorites((cur) => {
      const next = cur.includes(key) ? cur.filter((k) => k !== key) : [...cur, key];
      try {
        localStorage.setItem(KEY, JSON.stringify(next));
      } catch {
        /* penyimpanan diblokir: favorit hanya berlaku di sesi ini */
      }
      return next;
    });
  }, []);
  return { favorites, toggle };
}
