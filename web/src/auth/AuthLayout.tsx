import type { ReactNode } from "react";

import { APP_NAME } from "../config";

/** Kartu tengah tanpa shell untuk halaman auth. */
export function AuthLayout({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="grid min-h-dvh place-items-center bg-bg p-4 text-fg">
      <div className="w-full max-w-sm rounded-lg border border-border bg-surface p-6">
        <p className="text-sm text-muted">{APP_NAME}</p>
        <h1 className="mb-4 text-xl font-semibold">{title}</h1>
        {children}
      </div>
    </main>
  );
}
