import { Dialog, DialogContent } from "@erp/ui";
import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";

import { useOptionalAuth } from "../auth/AuthProvider";
import { useI18n } from "../i18n-context";
import { useRouter } from "../router";
import { flattenLeaves } from "./menu";
import type { MenuNode } from "./menu";
import type { Prefs } from "./TopBar";

interface Entry {
  id: string;
  label: string;
  kind: "navigation" | "actions";
  hint: string;
  run: () => void;
}

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  menu: MenuNode[];
  prefs: Prefs;
}

export function CommandPalette({ open, onOpenChange, menu, prefs }: Props) {
  const { t } = useI18n();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title={t("palette.title")} hideTitle className="top-[8vh] p-0">
        <PaletteBody menu={menu} prefs={prefs} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function PaletteBody({ menu, prefs, onClose }: { menu: MenuNode[]; prefs: Prefs; onClose: () => void }) {
  const { t } = useI18n();
  const { navigate } = useRouter();
  const authed = useOptionalAuth()?.status === "authenticated";
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLUListElement>(null);

  const entries = useMemo<Entry[]>(() => {
    const nav = flattenLeaves(menu).map(({ node, trail }) => ({
      id: `nav-${node.key}`,
      label: [...trail, node].map((n) => t(n.label)).join(" › "),
      kind: "navigation" as const,
      hint: t("palette.group.navigation"),
      run: () => navigate(node.route!),
    }));
    const actions: Entry[] = [
      {
        id: "act-theme",
        label: `${t("shell.theme")}: ${t(prefs.theme === "dark" ? "shell.theme.light" : "shell.theme.dark")}`,
        kind: "actions",
        hint: t("palette.group.actions"),
        run: prefs.toggleTheme,
      },
      {
        id: "act-density",
        label: `${t("shell.density")}: ${t(prefs.density === "compact" ? "shell.density.comfortable" : "shell.density.compact")}`,
        kind: "actions",
        hint: t("palette.group.actions"),
        run: prefs.toggleDensity,
      },
    ];
    if (authed) {
      actions.push({
        id: "act-profile",
        label: t("account.profile.title"),
        kind: "actions",
        hint: t("palette.group.actions"),
        run: () => navigate("/account/profile"),
      });
      actions.push({
        id: "act-sessions",
        label: t("auth.sessions.link"),
        kind: "actions",
        hint: t("palette.group.actions"),
        run: () => navigate("/account/sessions"),
      });
    }
    return [...nav, ...actions];
  }, [menu, prefs, t, navigate, authed]);

  const q = query.trim().toLowerCase();
  const results = q ? entries.filter((e) => e.label.toLowerCase().includes(q)) : entries;
  const idx = Math.min(active, Math.max(0, results.length - 1));

  useEffect(() => {
    listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest" });
  }, [idx, query]);

  const run = (e: Entry | undefined) => {
    if (!e) return;
    onClose();
    e.run();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    const n = results.length;
    if (!n) return;
    if (e.key === "ArrowDown") { e.preventDefault(); setActive((idx + 1) % n); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((idx - 1 + n) % n); }
    else if (e.key === "Home") { e.preventDefault(); setActive(0); }
    else if (e.key === "End") { e.preventDefault(); setActive(n - 1); }
    else if (e.key === "Enter") { e.preventDefault(); run(results[idx]); }
  };

  return (
    <div>
      <div className="border-b border-border p-3">
        <label htmlFor="palette-input" className="sr-only">{t("palette.title")}</label>
        <input
          id="palette-input"
          role="combobox"
          aria-expanded="true"
          aria-controls="palette-list"
          aria-autocomplete="list"
          aria-activedescendant={results[idx] ? `opt-${results[idx].id}` : undefined}
          autoComplete="off"
          value={query}
          placeholder={t("palette.placeholder")}
          onChange={(e) => { setQuery(e.target.value); setActive(0); }}
          onKeyDown={onKeyDown}
          className="h-ctl w-full rounded-md border border-border bg-surface px-3 text-fg placeholder:text-muted"
        />
      </div>
      <ul id="palette-list" role="listbox" aria-label={t("palette.title")} ref={listRef} className="max-h-[50vh] overflow-y-auto p-2">
        {results.map((e, i) => (
          <li
            key={e.id}
            id={`opt-${e.id}`}
            role="option"
            aria-selected={i === idx}
            onMouseMove={() => setActive(i)}
            onClick={() => run(e)}
            className="flex cursor-pointer items-center justify-between gap-3 rounded-md px-3 py-2 aria-selected:bg-primary aria-selected:text-primary-fg"
          >
            <span className="truncate">{e.label}</span>
            <span className="shrink-0 text-xs opacity-80">{e.hint}</span>
          </li>
        ))}
      </ul>
      {!results.length && <p className="px-5 pb-4 text-muted">{t("palette.empty")}</p>}
      <div role="status" className="sr-only">{results.length ? t("palette.results", { count: results.length }) : t("palette.empty")}</div>
      <p className="border-t border-border px-4 py-2 text-xs text-muted">{t("palette.hint")}</p>
    </div>
  );
}
