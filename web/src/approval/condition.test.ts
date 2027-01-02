import { describe as suite, expect, it } from "vitest";

import { t } from "@erp/i18n";

import { compareDecimal, describe, emptyDraft, formatDecimal, hasGroupedAmount, newRow, parseCondition, parseText, serialize, toEditorMode, toJsonMode, validate } from "./condition";

const U = "0192a000-0000-7000-8000-000000000001";
const p = (field: string, op: string, value?: unknown) => (value === undefined ? { field, op } : { field, op, value });

suite("round-trip kondisi", () => {
  it.each([
    ["predikat tunggal", p("amount", "gt", "50000000")],
    ["desimal presisi panjang", p("amount", "eq", "12345678901234567.8900")],
    ["nominal integer tetap angka", p("amount", "lte", 500)],
    ["nol di depan", p("amount", "gte", "007.50")],
    ["grup satu baris tetap terbungkus", { all: [p("amount", "gt", "1")] }],
    ["any dengan beberapa tipe", { any: [p("branch_id", "in", [U, U]), p("category_ids", "contains_any", [U]), p("department_id", "is_empty")] }],
    ["between", p("amount", "between", ["-1.5", "10"])],
    ["custom teks mirip boolean/angka", { all: [p("custom.a", "eq", "true"), p("custom.a", "eq", "5"), p("custom.a", "eq", " x, y ")] }],
    ["custom boolean dan integer", { all: [p("custom.a", "eq", false), p("custom.b", "in", [1, -2]), p("custom.kode_1", "gt", 0)] }],
    ["nominal daftar campuran (#190)", p("amount", "in", [100, "200.5"])],
    ["nominal daftar campuran dalam grup", { any: [p("amount", "not_in", ["1.25", 7, "8"])] }],
  ])("%s", (_, cond) => {
    const model = parseCondition(cond);
    expect(model).not.toBeNull();
    expect(serialize(model!)).toStrictEqual(cond);
  });

  it.each([
    ["bersarang", { all: [{ any: [p("amount", "gt", "1")] }] }],
    ["not", { not: p("amount", "gt", "1") }],
    ["kunci tambahan", { field: "amount", op: "gt", value: "1", x: 1 }],
    ["all dan any", { all: [p("amount", "gt", "1")], any: [] }],
    ["grup kosong", { all: [] }],
    ["lebih dari 20", { all: Array.from({ length: 21 }, () => p("amount", "gt", "1")) }],
    ["field asing", p("salary", "gt", "1")],
    ["field custom tanpa kode", p("custom", "eq", "1")],
    ["operator tak cocok", p("branch_id", "gt", U)],
    ["tipe campuran", p("custom.a", "in", [1, "1"])],
    ["float", p("amount", "gt", 1.5)],
    ["eksponen", p("amount", "gt", "1e5")],
    ["teks berbaris", p("custom.a", "eq", "a\nb")],
    ["string kosong", p("custom.a", "eq", "")],
    ["is_empty dengan value null", { field: "amount", op: "is_empty", value: null }],
    ["between tiga nilai", p("amount", "between", ["1", "2", "3"])],
    ["uuid bukan string", p("branch_id", "eq", 1)],
  ])("tak terwakili: %s", (_, cond) => expect(parseCondition(cond)).toBeNull());

  it("teks JSON: angka yang akan diubah JSON.parse ditolak", () => {
    for (const n of ["5.0", "1e3", "12345678901234567890"]) {
      expect(parseText(`{"field":"amount","op":"gt","value":${n}}`)).toEqual({ ok: false, reason: "number" });
    }
    expect(parseText('{"field":"custom.a","op":"eq","value":"1.5e3"}').ok).toBe(true);
    expect(parseText("[1]")).toEqual({ ok: false, reason: "json" });
    expect(parseText("  ")).toEqual({ ok: true, value: null });
  });

  it("validasi menandai nilai salah", () => {
    const row = { ...newRow(), values: ["50.000.000"] };
    expect(validate({ match: "all", wrapped: false, rows: [row] })).toEqual({ [`${row.id}.0`]: "decimal" });
  });

  it.each(["50.000", "1.500"])("nominal %s ditolak karena mirip pemisah ribuan", (v) => {
    const row = { ...newRow(), values: [v] };
    expect(validate({ match: "all", wrapped: false, rows: [row] })).toEqual({ [`${row.id}.0`]: "decimal" });
    // Kondisi tersimpan dengan nilai seperti ini tetap utuh lewat mode JSON.
    expect(parseCondition({ field: "amount", op: "gt", value: v })).toBeNull();
  });

  it("#458: pembanding urutan field kustom juga menolak 1.500", () => {
    const row = { ...newRow(), field: "custom" as const, key: "qty", op: "gt" as const, values: ["1.500"] };
    expect(validate({ match: "all", wrapped: false, rows: [row] })).toEqual({ [`${row.id}.0`]: "decimal" });
  });

  it("pindah mode: isian belum lengkap dipulihkan; JSON yang diubah dan tak terwakili ditolak", () => {
    const draft = { ...emptyDraft(), model: { match: "all" as const, wrapped: false, rows: [newRow()] } };
    const json = toJsonMode(draft);
    expect(toEditorMode(json)).toEqual({ draft: { ...json, mode: "editor" } });
    expect(toEditorMode({ ...json, text: '{"not":{"field":"amount","op":"is_empty"}}' })).toEqual({ error: "unsupported" });
    expect(toEditorMode({ ...json, text: "{" })).toEqual({ error: "json" });
  });

  it("kalimat terlokalisasi tanpa float", () => {
    const model = parseCondition({ any: [p("amount", "gt", "12345678901234567.50"), p("custom.cc", "eq", "OPS")] })!;
    expect(describe(model, (k, params) => t(k, params, "id"), "id")).toBe('Nominal lebih dari 12.345.678.901.234.567,50 atau Kolom khusus cc sama dengan "OPS"');
    expect(formatDecimal("-0.5", "en")).toBe("-0.5");
  });
});

suite("#190: batas terbalik & nominal berkelompok", () => {
  it("membandingkan desimal tanpa float", () => {
    expect(compareDecimal("100", "1")).toBe(1);
    expect(compareDecimal("1.50", "1.5")).toBe(0);
    expect(compareDecimal("-2", "-1.999")).toBe(-1);
    expect(compareDecimal("12345678901234567.0001", "12345678901234567")).toBe(1);
  });

  it("antara dengan batas terbalik ditandai, batas sama boleh", () => {
    const reversed = parseCondition(p("amount", "between", ["1", "100"]))!;
    const row = reversed.rows[0]!;
    expect(validate({ ...reversed, rows: [{ ...row, values: ["100", "1"] }] })).toStrictEqual({ [`${row.id}.1`]: "range" });
    expect(validate({ ...reversed, rows: [{ ...row, values: ["5", "5"] }] })).toStrictEqual({});
  });

  it("mode JSON: nominal seperti 1.500 diberi peringatan", () => {
    expect(hasGroupedAmount(p("amount", "gt", "1.500"))).toBe(true);
    expect(hasGroupedAmount({ all: [p("amount", "between", ["1", "2.000"])] })).toBe(true);
    expect(hasGroupedAmount(p("custom.qty", "gt", "1.000"))).toBe(true);
    expect(hasGroupedAmount(p("amount", "gt", "1500"))).toBe(false);
    expect(hasGroupedAmount(p("amount", "gt", "1.5"))).toBe(false);
    expect(hasGroupedAmount(p("branch_id", "eq", U))).toBe(false);
  });
});

suite("#190: daftar nominal campuran & nama company/cabang", () => {
  const U2 = "0192A000-0000-7000-8000-000000000002";
  const U3 = "0192a000-0000-7000-8000-000000000003";

  it("nominal campuran tetap persis saat diedit, nilai baru menjadi teks", () => {
    const model = parseCondition(p("amount", "in", [100, "200.5"]))!;
    const row = model.rows[0]!;
    expect(serialize({ ...model, rows: [{ ...row, values: [...row.values, "300"] }] })).toStrictEqual(p("amount", "in", [100, "200.5", "300"]));
    expect(validate(model)).toStrictEqual({});
  });

  it("kalimat memakai nama company/cabang bila dikenal (tanpa peka huruf), selain itu awalan UUID", () => {
    const model = parseCondition({ all: [p("company_id", "eq", U), p("branch_id", "in", [U2, U3])] })!;
    const names = { [U]: "PT Satu", [U2.toLowerCase()]: "Cabang Utama" };
    const text = describe(model, t, "id", names);
    expect(text).toContain("PT Satu");
    expect(text).toContain("Cabang Utama");
    expect(text).toContain(U3.slice(0, 8));
    expect(describe(model, t, "id")).not.toContain("PT Satu");
  });
});
