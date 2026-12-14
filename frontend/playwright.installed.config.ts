import { defineConfig, devices } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const runDir = resolve(process.env.GF_INSTALLED_E2E_RUN_DIR ?? '../artifacts/2026-12-13-realworld-remote-fencing/installed-wheel')
const runtime = JSON.parse(readFileSync(join(runDir, 'runtime.json'), 'utf8')) as { url: string }
export default defineConfig({
  testDir: './e2e',
  testMatch: 'installed-wheel.spec.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 8_000 },
  reporter: [['list'], ['json', { outputFile: join(runDir, 'playwright-results.json') }]],
  use: { baseURL: runtime.url, trace: 'retain-on-failure', ...devices['Desktop Chrome'] },
})
