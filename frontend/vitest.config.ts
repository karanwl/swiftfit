import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "node:path";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./vitest.setup.ts"],
    // `e2e/` is Playwright's — its specs import @playwright/test, which throws
    // under Vitest. The legacy app is still on disk until cutover.
    //
    // The extension's `.cjs` files are Node's own test runner's, run by
    // `npm run test:extension`; Vitest collects `*.test.cjs` too and cannot
    // execute them. Its `.ts` tests beside them are Vitest's and still run.
    exclude: ["legacy/**", "e2e/**", "node_modules/**", ".next/**", "**/*.test.cjs"],
  },
  resolve: { alias: { "@": path.resolve(__dirname, ".") } },
});
