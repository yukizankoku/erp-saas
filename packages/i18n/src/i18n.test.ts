import { beforeAll, describe, expect, it } from "vitest";

import en from "./locales/en.json";
import { businessDate, catalogs, formatBytes, formatCurrency, formatDateTime, formatNumber, isLocaleLoaded, loadLocale, resolveLocale, roundMoney, t } from "./index";

describe("katalog lazy", () => {
  it("en tidak dimuat sebelum diminta; sebelum itu t memakai fallback id", async () => {
    expect(isLocaleLoaded("id")).toBe(true);
    expect(isLocaleLoaded("en")).toBe(false);
    expect(t("app.welcome", { name: "X" }, "en")).toBe("Selamat datang di X");
    await loadLocale("en");
    await loadLocale("en"); // idempoten
    expect(isLocaleLoaded("en")).toBe(true);
    expect(t("app.welcome", { name: "X" }, "en")).toBe("Welcome to X");
  });
});

describe("t & locale", () => {
  beforeAll(() => loadLocale("en"));
  it("menerjemahkan dengan parameter", () => {
    expect(t("app.welcome", { name: "X" })).toBe("Selamat datang di X");
    expect(t("app.welcome", { name: "X" }, "en")).toBe("Welcome to X");
  });
  it("fallback ke kunci", () => {
    expect(t("tidak.ada")).toBe("tidak.ada");
  });
  it("urutan preferensi user -> company -> id", () => {
    expect(resolveLocale("en", "id")).toBe("en");
    expect(resolveLocale(null, "en")).toBe("en");
    expect(resolveLocale("xx", undefined)).toBe("id");
  });
  it("kunci id dan en identik", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(catalogs.id).sort());
  });
});

describe("format", () => {
  it("angka id-ID", () => {
    expect(formatNumber(1234567.89, "id")).toBe("1.234.567,89");
    expect(formatNumber(1234567.89, "en")).toBe("1,234,567.89");
  });
  it("mata uang mengikuti presisi", () => {
    expect(formatCurrency(1234567, "IDR", "id").replace(/\s/g, " ")).toBe("Rp 1.234.567");
    expect(formatCurrency(1234.5, "USD", "en")).toBe("$1,234.50");
  });
  it("waktu UTC ke zona user", () => {
    expect(formatDateTime("2026-03-10T16:30:00Z", "Asia/Jakarta", "en", { hour: "2-digit", minute: "2-digit", hour12: false })).toBe("23:30");
    expect(formatDateTime("2026-03-10T16:30:00Z", "Asia/Makassar", "en", { hour: "2-digit", minute: "2-digit", hour12: false })).toBe("00:30");
  });
  it("tanggal bisnis 23:30 WIB", () => {
    expect(businessDate("2026-03-10T16:30:00Z", "Asia/Jakarta")).toBe("2026-03-10");
    expect(businessDate("2026-03-10T16:30:00Z", "Asia/Makassar")).toBe("2026-03-11");
  });
});

describe("roundMoney", () => {
  it("IDR 0 desimal, half-up", () => {
    expect(roundMoney("100.5", "IDR")).toBe("101");
    expect(roundMoney("100.49", "IDR")).toBe("100");
    expect(roundMoney("-100.5", "IDR")).toBe("-101");
  });
  it("USD 2 desimal", () => {
    expect(roundMoney("1.005", "USD")).toBe("1.01");
    expect(roundMoney("2", "USD")).toBe("2.00");
    expect(roundMoney("0.004", "USD")).toBe("0.00");
  });
  it("mata uang tak dikenal", () => {
    expect(() => roundMoney("1", "ZZZ")).toThrow();
  });
});

describe("formatBytes", () => {
  it("basis 1024, mengikuti locale", () => {
    expect(formatBytes(0, "en")).toBe("0 byte");
    expect(formatBytes(200 * 1024 * 1024, "en")).toBe("200 MB");
    expect(formatBytes(1024 * 1024 - 1, "en")).toBe("1 MB");
    expect(formatBytes(1.5 * 1024 ** 3, "id").replace(/\s/g, " ")).toBe("1,5 GB");
  });
});
