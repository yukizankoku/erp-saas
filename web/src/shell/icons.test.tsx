import { describe, expect, it } from "vitest";

import { hasIcon } from "./icons";

// Nilai `icon=` di backend/app/modules/*/manifest.py (dicek juga oleh scripts/tests/test_menu_icons.py).
const MANIFEST_ICONS = [
  "check-circle",
  "paperclip",
  "history",
  "key",
  "coins",
  "toggle",
  "shield",
  "bell",
  "hash",
  "building",
  "trash",
  "gauge",
  "sliders",
  "users",
];

describe("ikon manifest modul", () => {
  it.each(MANIFEST_ICONS)("%s punya path sendiri (bukan fallback box)", (name) => {
    expect(hasIcon(name)).toBe(true);
  });

  it("nama tak dikenal tidak dianggap ada", () => {
    expect(hasIcon("toString")).toBe(false);
    expect(hasIcon("tidak-ada")).toBe(false);
  });
});
