import { useCallback, useRef, useState } from "react";

import { useErrorMessage } from "../auth/errors";

/** Kirim sekali (klik ganda diabaikan) dengan pesan galat terjemahan; `run` tidak pernah melempar. */
export function useSubmit() {
  const errorMessage = useErrorMessage();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const guard = useRef(false);
  const run = async (action: () => Promise<void>): Promise<void> => {
    if (guard.current) return;
    guard.current = true;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      guard.current = false;
      setBusy(false);
    }
  };
  const clear = useCallback(() => setError(null), []);
  return { busy, error, setError, clear, run };
}
