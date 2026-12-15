import { Input, cx } from "@erp/ui";
import { useMemo, useState } from "react";
import type { KeyboardEvent } from "react";

import { APP_NAME } from "../config";
import { useI18n } from "../i18n-context";
import { Link, useRouter } from "../router";
import { Icon } from "./icons";
import { filterMenu, flattenLeaves } from "./menu";
import type { MenuNode } from "./menu";
import { useFavorites } from "./useFavorites";

interface Props {
  menu: MenuNode[];
  collapsed: boolean;
  onToggleCollapsed: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

const itemCls = "flex min-w-0 flex-1 items-center gap-3 rounded-md px-3 py-2 hover:bg-surface-2 aria-[current=page]:bg-info-bg aria-[current=page]:font-semibold aria-[current=page]:text-info";

export function Sidebar({ menu, collapsed, onToggleCollapsed, mobileOpen, onCloseMobile }: Props) {
  const { t } = useI18n();
  const { path } = useRouter();
  const { favorites, toggle } = useFavorites();
  const [query, setQuery] = useState("");
  const [closed, setClosed] = useState<Set<string>>(new Set());
  // Mode ciut hanya berlaku di desktop; di drawer mobile menu selalu penuh.
  const mini = collapsed;

  const q = query.trim().toLowerCase();
  const visible = useMemo(
    () => (q ? filterMenu(menu, (n) => t(n.label).toLowerCase().includes(q)) : menu),
    [menu, q, t],
  );
  const favNodes = useMemo(
    () => flattenLeaves(menu).filter((l) => favorites.includes(l.node.key)).map((l) => l.node),
    [menu, favorites],
  );

  // Navigasi keyboard: ↑/↓/Home/End berpindah antar item; ←/→ menutup/membuka grup.
  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>("[data-nav-item]"));
    const i = items.indexOf(document.activeElement as HTMLElement);
    let next = -1;
    if (e.key === "ArrowDown") next = Math.min(items.length - 1, i + 1);
    else if (e.key === "ArrowUp") next = Math.max(0, i - 1);
    else if (e.key === "Home" && i >= 0 && e.target !== e.currentTarget.querySelector("input")) next = 0;
    else if (e.key === "End" && i >= 0 && e.target !== e.currentTarget.querySelector("input")) next = items.length - 1;
    if (next < 0) return;
    e.preventDefault();
    items[next]?.focus();
  };

  const toggleGroup = (key: string, open?: boolean) =>
    setClosed((cur) => {
      const next = new Set(cur);
      const isOpen = !cur.has(key);
      if (open === undefined ? isOpen : !open) next.add(key);
      else next.delete(key);
      return next;
    });

  const renderLeaf = (n: MenuNode) => {
    const name = t(n.label);
    const fav = favorites.includes(n.key);
    return (
      <li key={n.key} className="group flex items-center">
        <Link to={n.route ?? "#"} data-nav-item aria-current={path === n.route ? "page" : undefined} className={itemCls} onClick={onCloseMobile}>
          <Icon name={n.icon} />
          <span className="truncate">{name}</span>
        </Link>
        <button
          type="button"
          data-nav-item
          aria-pressed={fav}
          aria-label={t(fav ? "shell.favorite.remove" : "shell.favorite.add", { name })}
          onClick={() => toggle(n.key)}
          className={cx("mr-1 rounded-md p-2 text-muted hover:bg-surface-2", fav ? "text-warning" : "")}
        >
          <Icon name="star" filled={fav} className="size-4" />
        </button>
      </li>
    );
  };

  const renderNode = (n: MenuNode) => {
    if (!n.children.length) return renderLeaf(n);
    const name = t(n.label);
    const open = q ? true : !closed.has(n.key);
    return (
      <li key={n.key}>
        <button
          type="button"
          data-nav-item
          aria-expanded={open}
          aria-controls={`grp-${n.key}`}
          onClick={() => toggleGroup(n.key)}
          onKeyDown={(e) => {
            if (e.key === "ArrowRight" && !open) { e.preventDefault(); toggleGroup(n.key, true); }
            if (e.key === "ArrowLeft" && open) { e.preventDefault(); toggleGroup(n.key, false); }
          }}
          className="flex w-full items-center gap-3 rounded-md px-3 py-2 font-medium hover:bg-surface-2"
        >
          <Icon name={n.icon} />
          <span className="flex-1 truncate text-left">{name}</span>
          <Icon name="chevron" className={cx("size-4 transition-transform", open ? "" : "-rotate-90")} />
        </button>
        {open && (
          <ul id={`grp-${n.key}`} className="ml-4 border-l border-border pl-2">
            {n.children.map(renderNode)}
          </ul>
        )}
      </li>
    );
  };

  /** Mode ciut: satu ikon per modul/menu akar; grup membuka rute daun pertamanya. */
  const renderMini = (n: MenuNode) => {
    const first = flattenLeaves([n])[0]?.node.route ?? "#";
    const name = t(n.label);
    const active = flattenLeaves([n]).some((l) => l.node.route === path);
    return (
      <li key={n.key}>
        <Link to={first} data-nav-item aria-label={name} title={name} aria-current={active ? "page" : undefined} className={cx(itemCls, "justify-center")}>
          <Icon name={n.icon} />
        </Link>
      </li>
    );
  };

  return (
    <>
      {mobileOpen && <div className="fixed inset-0 z-30 bg-black/40 md:hidden" aria-hidden="true" onClick={onCloseMobile} />}
      <aside
        className={cx(
          "flex-col border-r border-border bg-surface",
          mobileOpen ? "max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-40 max-md:flex max-md:w-72" : "max-md:hidden",
          "md:flex",
          mini ? "md:w-16" : "md:w-64",
        )}
      >
        <div className="flex h-14 shrink-0 items-center gap-2 border-b border-border px-3">
          <span className="grid size-8 shrink-0 place-items-center rounded-md bg-primary font-bold text-primary-fg" aria-hidden="true">
            {APP_NAME.charAt(0)}
          </span>
          {!mini && <span className="flex-1 truncate font-semibold">{APP_NAME}</span>}
          <button type="button" onClick={onCloseMobile} aria-label={t("shell.menu.close")} className="rounded-md p-2 hover:bg-surface-2 md:hidden">
            <span aria-hidden="true">×</span>
          </button>
        </div>

        <nav aria-label={t("shell.sidebar")} onKeyDown={onKeyDown} className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-2">
          {!mini && (
            <div className="mb-2">
              <label htmlFor="menu-search" className="sr-only">{t("shell.menu.search")}</label>
              <Input
                id="menu-search"
                type="search"
                data-nav-item
                value={query}
                placeholder={t("shell.menu.search.placeholder")}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
          )}
          {!mini && !q && favNodes.length > 0 && (
            <section aria-labelledby="fav-h" className="mb-2">
              <h2 id="fav-h" className="px-3 py-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("shell.favorites")}</h2>
              <ul>{favNodes.map((n) => renderLeaf({ ...n, key: n.key }))}</ul>
            </section>
          )}
          {mini ? (
            <ul>{menu.map(renderMini)}</ul>
          ) : visible.length ? (
            <ul>{visible.map(renderNode)}</ul>
          ) : (
            <p role="status" className="px-3 py-2 text-muted">{t("shell.menu.empty")}</p>
          )}
        </nav>

        <div className="hidden shrink-0 border-t border-border p-2 md:block">
          <button
            type="button"
            onClick={onToggleCollapsed}
            aria-expanded={!mini}
            aria-label={t(mini ? "shell.sidebar.expand" : "shell.sidebar.collapse")}
            title={t(mini ? "shell.sidebar.expand" : "shell.sidebar.collapse")}
            className="flex w-full items-center justify-center gap-2 rounded-md p-2 text-muted hover:bg-surface-2"
          >
            <Icon name="collapse" className={cx("size-5", mini ? "rotate-180" : "")} />
            {!mini && <span>{t("shell.sidebar.collapse")}</span>}
          </button>
        </div>
      </aside>
    </>
  );
}
