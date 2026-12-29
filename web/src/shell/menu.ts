/** Bentuk mengikuti `MenuNode` backend (`menu_for`, modul enablement). `label` = kunci i18n.
 *  Sumber utama kini `GET /modules/menu` (`MenuContext`); `STATIC_MENU` = cadangan bila endpoint belum ada / dev tanpa login. */
export interface MenuNode {
  key: string;
  label: string;
  module: string;
  icon: string;
  order: number;
  route: string | null;
  /** Kunci model: rute ini memakai halaman daftar + form generik (`ModelRecords`). */
  model?: string;
  children: MenuNode[];
}

const leaf = (key: string, module: string, icon: string, order: number, route: string): MenuNode => ({
  key, label: `menu.${key}`, module, icon, order, route, children: [],
});
const group = (key: string, icon: string, order: number, children: MenuNode[]): MenuNode => ({
  key, label: `menu.${key}`, module: key, icon, order, route: null, children,
});

export const STATIC_MENU: MenuNode[] = [
  leaf("home", "core", "home", 0, "/"),
  leaf("approval.inbox", "approval", "book", 5, "/approvals"),
  group("sales", "cart", 10, [
    leaf("sales.orders", "sales", "cart", 10, "/sales/orders"),
    leaf("sales.customers", "sales", "cart", 20, "/sales/customers"),
  ]),
  group("purchasing", "bag", 20, [
    leaf("purchasing.orders", "purchasing", "bag", 10, "/purchasing/orders"),
    leaf("purchasing.vendors", "purchasing", "bag", 20, "/purchasing/vendors"),
  ]),
  group("inventory", "box", 30, [
    leaf("inventory.products", "inventory", "box", 10, "/inventory/products"),
    leaf("inventory.stock", "inventory", "box", 20, "/inventory/stock"),
  ]),
  group("accounting", "book", 40, [
    leaf("accounting.journals", "accounting", "book", 10, "/accounting/journals"),
    leaf("accounting.reports", "accounting", "book", 20, "/accounting/reports"),
  ]),
  group("settings", "gear", 90, [
    leaf("settings.users", "settings", "gear", 10, "/settings/users"),
    leaf("catalog", "settings", "gear", 90, "/_catalog"),
    leaf("records", "settings", "gear", 91, "/_records"),
  ]),
];

export function flattenLeaves(nodes: MenuNode[], trail: MenuNode[] = []): { node: MenuNode; trail: MenuNode[] }[] {
  return nodes.flatMap((n) =>
    n.children.length ? flattenLeaves(n.children, [...trail, n]) : n.route ? [{ node: n, trail }] : [],
  );
}

/** Rantai node dari akar ke daun untuk rute tertentu (untuk breadcrumb). */
export function findTrail(nodes: MenuNode[], path: string): MenuNode[] {
  const hit = flattenLeaves(nodes).find((l) => l.node.route === path);
  return hit ? [...hit.trail, hit.node] : [];
}

export function filterMenu(nodes: MenuNode[], matches: (n: MenuNode) => boolean): MenuNode[] {
  return nodes.flatMap((n) => {
    if (!n.children.length) return matches(n) ? [n] : [];
    if (matches(n)) return [n];
    const kids = filterMenu(n.children, matches);
    return kids.length ? [{ ...n, children: kids }] : [];
  });
}
