import "@testing-library/jest-dom/vitest";

// Tes memakai bahasa Indonesia secara default (jsdom bawaannya en-US).
Object.defineProperty(window.navigator, "language", { value: "id-ID", configurable: true });

import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// `findBy…` dan `waitFor` bawaannya menyerah setelah 1 detik, kurang saat mesin CI sibuk (#380). Hanya uji yang memang
// gagal yang menunggu selama ini; batas per uji ada di vitest.config.ts.
configure({ asyncUtilTimeout: 5000 });

afterEach(() => {
  cleanup();
  sessionStorage.clear(); // draf isian form (records/drafts.ts) tidak terbawa ke uji berikutnya
});
