/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// A local dev server that sends API calls to a backend on 8470, or to QFIT_BACKEND when set.
const backend = process.env.QFIT_BACKEND ?? "http://127.0.0.1:8470";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5174,
    strictPort: true,
    // the object form keeps the browser's Host header, which the server checks against Origin on every POST
    proxy: { "/api": { target: backend }, "/tiles": { target: backend } },
  },
  // no asset is inlined as a data: URL, which the server's Content-Security-Policy would block for fonts
  build: { outDir: "dist", assetsInlineLimit: 0 },
  // MapLibre starts its worker as a module
  worker: { format: "es" },
  test: { include: ["tests/unit/**/*.test.ts"] },
});
