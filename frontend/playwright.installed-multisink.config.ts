import { defineConfig, devices } from '@playwright/test'
import { resolve } from 'node:path'

const root = resolve('..')
const runDir = resolve(process.env.GRANTFENCE_MULTISINK_EVIDENCE
  ?? resolve(root, 'artifacts/2026-12-14-final-gate/installed-wheel-multisink'))
const installedPython = resolve(runDir, 'venv/bin/python')

export default defineConfig({
  testDir: './e2e',
  testMatch: 'multisink.spec.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 10_000 },
  reporter: [['list'], ['json', { outputFile: resolve(runDir, 'playwright-results.json') }]],
  use: { baseURL: 'http://127.0.0.1:18767', trace: 'retain-on-failure',
    screenshot: 'only-on-failure', ...devices['Desktop Chrome'] },
  webServer: {
    command: `${installedPython} e2e/multisink_fixture.py`,
    url: 'http://127.0.0.1:18767/',
    reuseExistingServer: false,
    timeout: 90_000,
    stdout: 'pipe', stderr: 'pipe',
    env: { ...process.env, PATH: `${resolve(runDir, 'venv/bin')}:${process.env.PATH ?? ''}`,
      PYTHONPATH: '', GRANTFENCE_MULTISINK_EVIDENCE: runDir },
  },
})
