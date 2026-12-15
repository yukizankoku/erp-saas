import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { App } from "./App";
import { jsonResponse, mockApi, TOKEN } from "./auth/test-utils";
import { APP_NAME } from "./config";

describe("App", () => {
  beforeEach(() => window.history.replaceState(null, "", "/"));

  it("menampilkan nama aplikasi dari konfigurasi saat sesi aktif", async () => {
    const fetchFn = mockApi({ "POST /api/v1/auth/refresh": () => jsonResponse(200, TOKEN) });
    render(<App fetchFn={fetchFn} />);
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent(APP_NAME);
  });
});
