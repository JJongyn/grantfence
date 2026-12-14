import { defineConfig, devices } from '@playwright/test'
import { resolve } from 'node:path'

const repository = resolve('..')
const evidence = resolve(process.env.GRANTFENCE_E2E_EVIDENCE ??
  resolve(repository, 'artifacts/2026-12-13-realworld-remote-fencing/source-browser'))
process.env.GRANTFENCE_E2E_EVIDENCE = evidence

export default defineConfig({
  testDir: './e2e',
  testIgnore: ['installed-wheel.spec.ts', 'multisink.spec.ts'],
  fullyParallel: false,
  workers: 1,
  timeout: 90_000,
  expect: { timeout: 8_000 },
  reporter: [['list'], ['json', { outputFile: resolve(evidence, 'playwright-results.json') }]],
  use: { baseURL: 'http://127.0.0.1:18766', trace: 'retain-on-failure', screenshot: 'only-on-failure', ...devices['Desktop Chrome'] },
  webServer: {
    command: 'uv run --project .. --locked --python 3.12.14 --managed-python python e2e/fixture.py',
    url: 'http://127.0.0.1:18766/',
    reuseExistingServer: false,
    timeout: 90_000,
    stdout: 'pipe', stderr: 'pipe',
    env: { ...process.env, GRANTFENCE_E2E_EVIDENCE: evidence },
  },
})
