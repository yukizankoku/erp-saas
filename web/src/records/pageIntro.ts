import { lazy } from "react";
import type { ComponentType, LazyExoticComponent } from "react";

export interface PageIntroProps {
  companyId: string;
  canCreate: boolean;
  /** Berubah setiap daftar dimuat ulang. */
  reloadKey: number;
  /** Data berubah: daftar dimuat ulang. */
  onChanged: () => void;
}

/** Bagian khusus modul di atas daftar generik (ADR 0021 §6). Hanya untuk yang tidak bisa datang dari metadata. */
export const PAGE_INTROS: Record<string, LazyExoticComponent<ComponentType<PageIntroProps>> | undefined> = {
  "accounting.account": lazy(() => import("../accounting/AccountTemplates")),
};
