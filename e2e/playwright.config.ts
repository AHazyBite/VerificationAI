import { defineConfig } from '@playwright/test'

// Runs against the demo stack (synthetic data only). `make e2e` resets and seeds it first.
export default defineConfig({
  testDir: './tests',
  timeout: 90_000,
  retries: 0,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'https://localhost:8443',
    ignoreHTTPSErrors: true, // Caddy's local certificate authority in the demo stack
    trace: 'off',            // traces would capture screen contents
    screenshot: 'off',
    video: 'off',
  },
})
