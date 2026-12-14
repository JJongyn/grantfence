import { defineConfig, devices } from '@playwright/test'
import { resolve } from 'node:path'
import process from 'node:process'

const root = resolve('..')
const evidence = process.env.GRANTFENCE_MULTISINK_EVIDENCE
  ?? resolve(root, 'artifacts/2026-12-14-final-gate/multisink-browser')

export default defineConfig({
  testDir: './e2e',
  testMatch: 'multisink.spec.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 10_000 },
  reporter: [['list'], ['json', { outputFile: resolve(evidence, 'playwright-results.json') }]],
  use: { baseURL: 'http://127.0.0.1:18767', trace: 'retain-on-failure',
    screenshot: 'only-on-failure', ...devices['Desktop Chrome'] },
  webServer: {
    command: 'uv run --project .. --locked --python 3.12.14 --managed-python python e2e/multisink_fixture.py',
    url: 'http://127.0.0.1:18767/',
    reuseExistingServer: false,
    timeout: 90_000,
    stdout: 'pipe', stderr: 'pipe',
    env: { ...process.env, GRANTFENCE_MULTISINK_EVIDENCE: evidence },
  },
})
