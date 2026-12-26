import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { jsonResponse, mockApi } from "../auth/test-utils";
import Modules from "../pages/Modules";

const CID = "0192a000-0000-7000-8000-0000000000aa";
const mod = (key: string, o: Record<string, unknown> = {}) => ({
  key, name: `module.${key}`, version: "1.0.0", icon: "gear", core: false, depends_on: [], enabled: true, company_enabled: true, ...o,
});

const f = mockApi({
  "GET /api/v1/modules": () => jsonResponse(200, [mod("org", { core: true }), mod("approval")]),
  "PUT /api/v1/modules/approval/enabled": () => jsonResponse(200, mod("approval", { company_enabled: false })),
});

vi.mock("../auth/AuthProvider", async () => {
  const { createApiClient } = await import("@erp/api-client");
  const api = createApiClient({ baseUrl: "http://localhost", fetch: (r: Request) => f(r) }).client;
  return { useAuth: () => ({ api }) };
});

describe("Modul per company", () => {
  it("toggle company mengirim company_id dan header X-Company-Id", async () => {
    render(<Modules companyId={CID} />);
    expect(await screen.findByText("Aktif (company)")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Aktifkan Organisasi untuk company aktif" })).toBeDisabled();
    fireEvent.click(screen.getByRole("switch", { name: "Aktifkan Approval untuk company aktif" }));
    fireEvent.click(await screen.findByRole("button", { name: "Nonaktifkan" }));
    await waitFor(() => expect(f.calls.some((c) => c.key.startsWith("PUT"))).toBe(true));
    expect(f.calls.find((c) => c.key.startsWith("PUT"))?.body).toEqual({ enabled: false, company_id: CID });
  });
});
