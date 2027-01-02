/** Numbers in record forms: typed in the user's language, API values never reinterpreted (#458). */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { jsonResponse, mockApi, problem, TOKEN } from "../auth/test-utils";
import { seriousViolations } from "../axe";
import { warehouseMeta } from "../org/metaFixtures";
import { draftKey, readDraft } from "./drafts";

const C1 = "0192a000-0000-7000-8000-000000000001";
const R1 = "0192a000-0000-7000-8000-0000000000a1";
const T1 = "0192a000-0000-7000-8000-0000000000f1";
const API = "/api/v1/demo/items";
const page = (items: unknown[]) => jsonResponse(200, { items, page: 1, page_size: 50, has_more: false, total: items.length });
const token = { ...TOKEN, access_token: `h.${btoa(JSON.stringify({ tid: T1 }))}.s` };

const base = warehouseMeta(true);
const field = (key: string, type: string, extra: Record<string, unknown> = {}) => ({
  key, label: { id: key, en: key }, type, custom: key.startsWith("cf."), required: false, readOnly: false,
  listDefault: false, searchable: false, sortable: false, filterable: false, groupable: false, ...extra,
});
const meta = {
  ...base, key: "demo.item", endpoints: { base: "/demo/items" },
  fields: [
    ...base.fields,
    field("qty", "number", { filterable: true, filterOps: ["eq"] }),
    field("price", "money"),
    field("cf.weight", "number", { scale: 4 }),
    field("cf.fee", "money", { scale: 4, currency: "IDR" }),
  ],
};
// Every value here would change if the API text were read as typed text.
const ROW = {
  id: R1, version: 3, company_id: C1, code: "WH1", name: "Gudang", branch_id: null,
  qty: "1.500", price: "2500.1250", custom_fields: { weight: "1.125", fee: { amount: "3.500", currency: "IDR" } },
};
const MENU = [{ key: "demo.item", label: "menu.org.warehouse", module: "demo", icon: "box", order: 1, route: "/demo/items", model: "demo.item", children: [] }];

function setup(handlers: Record<string, (r: Request) => Response | Promise<Response>> = {}, path = `/demo/items?id=${R1}`) {
  const f = mockApi({
    "POST /api/v1/auth/refresh": () => jsonResponse(200, token),
    "GET /api/v1/auth/tenants": () => jsonResponse(200, [{ tenant_id: T1, name: "Satu", slug: "satu" }]),
    "GET /api/v1/modules/menu": () => jsonResponse(200, MENU),
    "GET /api/v1/org/companies": () => page([{ id: C1, version: 1, code: "C1", legal_name: "PT Alfa", timezone: "Asia/Jakarta" }]),
    "GET /api/v1/meta/models/demo.item": () => jsonResponse(200, meta),
    [`GET ${API}`]: () => page([ROW]),
    [`GET ${API}/${R1}`]: () => jsonResponse(200, ROW),
    [`PATCH ${API}/${R1}`]: () => jsonResponse(200, { ...ROW, version: 4 }),
    ...handlers,
  });
  vi.stubGlobal("fetch", f);
  window.history.pushState(null, "", path);
  const view = render(<App />);
  const patches = () => f.calls.filter((c) => c.key.startsWith("PATCH")).map((c) => c.body);
  return { f, patches, ...view };
}

const input = (label: string) => screen.findByLabelText<HTMLInputElement>(new RegExp(`^${label}$`), { selector: "form input" });
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const click = (name: RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const SAVE = /^(Simpan|Save)$/;

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe.each([
  { locale: "id", shown: ["1,5", "2500,125", "1,125", "3,500"], typed: "1.500", read: "1500", readAs: "Dibaca sebagai 1.500", bad: "0.500", error: /Angka tidak terbaca/ },
  { locale: "en", shown: ["1.5", "2500.125", "1.125", "3.500"], typed: "1,500", read: "1500", readAs: "Read as 1,500", bad: "0,500", error: /Could not read this number/ },
])("numbers in $locale", ({ locale, shown, typed, read, readAs, bad, error }) => {
  beforeEach(() => localStorage.setItem("erp.locale", locale));
  const all = async () => [await input("qty"), await input("price"), await input("cf.weight"), await input("cf.fee")] as const;

  it("shows API values in the user's format and saving unchanged or another field keeps them", async () => {
    const s = setup();
    const inputs = await all();
    expect(inputs.map((el) => el.value)).toEqual(shown);
    for (const el of inputs) {
      fireEvent.focus(el);
      fireEvent.blur(el);
    }
    click(SAVE);
    expect(s.patches()).toEqual([]);
    type(await screen.findByDisplayValue("Gudang"), "Lain");
    click(SAVE);
    await vi.waitFor(() => expect(s.patches()).toEqual([{ name: "Lain" }]));
  });

  it("sends the interpreted value and shows it before saving", async () => {
    const s = setup();
    const inputs = await all();
    for (const el of inputs) type(el, typed);
    expect(inputs[0]).toHaveAccessibleDescription(readAs);
    for (const el of inputs) fireEvent.blur(el);
    expect(inputs.map((el) => el.value)).toEqual([read, read, read, read]);
    expect(inputs[0]).toHaveAccessibleDescription(readAs);
    expect(await seriousViolations(s.container)).toEqual([]);
    click(SAVE);
    await vi.waitFor(() => expect(s.patches()).toEqual([{ qty: read, price: read, custom_fields: { weight: read, fee: { amount: read, currency: "IDR" } } }]));
  });

  it("does not send unreadable input", async () => {
    const s = setup();
    const inputs = await all();
    for (const el of inputs) type(el, bad);
    click(SAVE);
    expect(screen.getAllByText(error)).toHaveLength(4);
    expect(inputs.map((el) => el.value)).toEqual([bad, bad, bad, bad]);
    expect(inputs[0]).toHaveAttribute("aria-invalid", "true");
    expect(s.patches()).toEqual([]);
  });

  it("keeps the meaning through a restored draft", async () => {
    const first = setup();
    type(await input("qty"), typed);
    type(await input("cf.fee"), bad);
    const key = draftKey({ userId: TOKEN.user.id, tenantId: T1, companyId: C1, model: "demo.item", id: R1 });
    expect(readDraft(key)?.values).toEqual({ qty: read, "cf.fee": { amount: `?${bad}`, currency: "IDR" } });
    first.unmount();
    const s = setup();
    expect(await input("qty")).toHaveValue(read);
    expect(await input("cf.fee")).toHaveValue(bad);
    expect(await input("cf.weight")).toHaveValue(shown[2]);
    type(await input("cf.fee"), "7");
    click(SAVE);
    await vi.waitFor(() => expect(s.patches()).toEqual([{ qty: read, custom_fields: { fee: { amount: "7", currency: "IDR" } } }]));
  });

  it("keeps the meaning after a 409 reload", async () => {
    let conflict = true;
    const newer = { ...ROW, version: 4, price: "4.500", custom_fields: { ...ROW.custom_fields, weight: "6.250" } };
    let loads = 0;
    const s = setup({
      [`GET ${API}/${R1}`]: () => jsonResponse(200, loads++ ? newer : ROW),
      [`PATCH ${API}/${R1}`]: () => {
        if (!conflict) return jsonResponse(200, newer);
        conflict = false;
        return problem(409, "record.version_conflict");
      },
    });
    type(await input("qty"), typed);
    click(SAVE);
    await screen.findByDisplayValue(locale === "id" ? "4,5" : "4.5");
    expect(await input("qty")).toHaveValue(typed);
    expect(await input("cf.weight")).toHaveValue(locale === "id" ? "6,250" : "6.250");
    click(SAVE);
    await vi.waitFor(() => expect(s.patches()).toEqual([{ qty: read }, { qty: read }]));
  });

  it("filters with the interpreted number and skips unreadable input", async () => {
    const s = setup({}, "/demo/items");
    const filter = await screen.findByLabelText("qty", { selector: "input[inputmode=decimal]" });
    const lists = () => s.f.calls.filter((c) => c.key === `GET ${API}`);
    const filtered = () => new URLSearchParams(lists().at(-1)?.search).get("filter[qty][eq]");
    type(filter, typed);
    await vi.waitFor(() => expect(filtered()).toBe(read));
    const before = lists().length;
    type(filter, bad);
    fireEvent.blur(filter);
    expect(within(filter.parentElement!).getByText(error)).toBeInTheDocument();
    await vi.waitFor(() => expect(lists().length).toBeGreaterThan(before));
    expect(filtered()).toBeNull();
  });
});
