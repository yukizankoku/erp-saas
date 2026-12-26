import { useEffect, useState } from "react";

/** Nilai yang baru ikut berubah setelah `value` stabil selama `delayMs` (debounce pencarian). */
export function useDebouncedValue<T>(value: T, delayMs = 300): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(id);
  }, [value, delayMs]);
  return debounced;
}
