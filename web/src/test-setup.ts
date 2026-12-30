import "@testing-library/jest-dom/vitest";

// Tes memakai bahasa Indonesia secara default (jsdom bawaannya en-US).
Object.defineProperty(window.navigator, "language", { value: "id-ID", configurable: true });

import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
  sessionStorage.clear(); // draf isian form (records/drafts.ts) tidak terbawa ke uji berikutnya
});
