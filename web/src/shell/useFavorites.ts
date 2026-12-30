import { useCallback, useState } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { userKey } from "../auth/userStorage";

function load(key: string): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(key) ?? "[]");
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

/** Menu favorit milik pengguna yang sedang masuk; ikut berganti bila akunnya berganti. */
export function useFavorites() {
  const key = userKey(useOptionalAuth(), "favorites");
  const [state, setState] = useState(() => ({ key, favorites: load(key) }));
  const current = state.key === key ? state : { key, favorites: load(key) };
  if (current !== state) setState(current);
  const toggle = useCallback(
    (item: string) => {
      setState((cur) => {
        const favorites = cur.favorites.includes(item) ? cur.favorites.filter((k) => k !== item) : [...cur.favorites, item];
        try {
          localStorage.setItem(cur.key, JSON.stringify(favorites));
        } catch {
          /* penyimpanan diblokir: favorit hanya berlaku di sesi ini */
        }
        return { ...cur, favorites };
      });
    },
    [],
  );
  return { favorites: current.favorites, toggle };
}
