import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Dev: `npm run dev` proxies /api to the backend on :8000. Production: nginx serves dist/ and /api from the same origin.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "./",
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.API_URL ?? "http://127.0.0.1:8000", changeOrigin: true } },
  },
  build: { outDir: "dist", sourcemap: false },
  // unit tests only; browser tests in e2e/ run with Playwright (`npm run e2e`)
  test: { include: ["src/**/*.test.ts"] },
});
