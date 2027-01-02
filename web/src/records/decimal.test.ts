import { describe, expect, it } from "vitest";

import { compareDecimal, editableDecimal, formatDecimal, readDecimal, sumDecimals } from "./decimal";

describe("readDecimal", () => {
  it.each([
    // typed, Indonesian, English
    ["1.500", "1500", "1.500"],
    ["1,500", "1.500", "1500"],
    ["1,5", "1.5", "1.5"],
    ["1.5", "1.5", "1.5"],
    ["1.5000", "1.5000", "1.5000"],
    ["1500,25", "1500.25", "1500.25"],
    ["1.500,25", "1500.25", "1500.25"],
    ["1,500.25", "1500.25", "1500.25"],
    ["1.500.000", "1500000", "1500000"],
    ["1,500,000", "1500000", "1500000"],
    ["Rp 1.500.000,50", "1500000.50", "1500000.50"],
    ["Rp.\u00a02\u202f000", "2000", "2000"],
    ["IDR 7", "7", "7"],
    ["7 idr", "7", "7"],
    ["-Rp5", "-5", "-5"],
    ["(Rp 1.500,5)", "-1500.5", "-1500.5"],
    ["Rp(5)", "-5", "-5"],
    ["5-", "-5", "-5"],
    ["-0", "0", "0"],
    ["007", "7", "7"],
    ["0,5", "0.5", "0.5"],
    [",5", "0.5", "0.5"],
    ["12345678901234567890,1234", "12345678901234567890.1234", "12345678901234567890.1234"],
    ["", "", ""],
    ["  ", "", ""],
  ])("%j", (typed, id, en) => {
    expect(readDecimal(typed, "id")).toBe(id);
    expect(readDecimal(typed, "en")).toBe(en);
  });

  it.each(["abc", "-", "Rp", "1.50.000", "1,50,000", "1.500,000.5", "1.5,000.000", "12.34,5", "0.500.000", "1,", "1.", "-(5)", "(-5)", "--5", "-5-", "1e3", "1Rp5", "+5"])(
    "%j is unreadable",
    (typed) => {
      expect(readDecimal(typed, "id")).toBeNull();
      expect(readDecimal(typed, "en")).toBeNull();
    },
  );

  it("malformed grouping in the ambiguous case is rejected, not guessed", () => {
    for (const v of ["0.500", "1500.000", ".500"]) expect(readDecimal(v, "id")).toBeNull();
    for (const v of ["0,500", "1500,000", ",500"]) expect(readDecimal(v, "en")).toBeNull();
  });

  it("a canonical API value survives display and re-reading in both languages", () => {
    for (const value of ["0", "1.5", "1.500", "0.500", "1500", "1500.000", "-1234567.0001", "100.00", "999999999999999.9999"]) {
      for (const locale of ["id", "en"] as const) expect(readDecimal(editableDecimal(value, locale), locale)).toBe(value);
    }
  });
});

describe("format, sum and compare", () => {
  it("groups without losing digits", () => {
    expect(formatDecimal("-12345678901234567.5000", "id")).toBe("-12.345.678.901.234.567,5000");
    expect(formatDecimal("1500.5", "en")).toBe("1,500.5");
  });

  it("is exact", () => {
    expect(sumDecimals(["0.1", "0.2"])).toBe("0.3");
    expect(sumDecimals(["9007199254740993", "-0.01"])).toBe("9007199254740992.99");
    expect(sumDecimals(["1", "-1.50"])).toBe("-0.50");
    expect(sumDecimals([])).toBe("0");
    expect(compareDecimal("1.50", "1.5")).toBe(0);
    expect(compareDecimal("-2", "1")).toBe(-1);
    expect(compareDecimal("9007199254740993", "9007199254740992")).toBe(1);
  });
});
