import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    testTimeout: 20_000, // di atas `asyncUtilTimeout`, supaya galatnya menyebut apa yang ditunggu
  },
});
