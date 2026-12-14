import { test, expect } from '@playwright/test'
import { readFile, mkdir, readdir, stat, writeFile } from 'node:fs/promises'
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'

const runDir = process.env.GF_INSTALLED_E2E_RUN_DIR!
const runtime = JSON.parse(await readFile(join(runDir, 'runtime.json'), 'utf8')) as {
  url: string; session_code: string; control_code: string; operator_token: string
  target_token: string; independent_token: string; target_grant_id: string
  child_grant_id: string; independent_grant_id: string
}

test('wheel-installed Control Center authenticates to its installed Broker and enforces revoke', async ({ page }) => {
  await mkdir(join(runDir, 'screenshots'), { recursive: true })
  await page.addInitScript(() => localStorage.setItem('gf-refresh-seconds', '0'))
  const before = await fetch('http://127.0.0.1:18775/v1/agent/operations', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${runtime.target_token}` }, body: JSON.stringify({ tool_id: 'demo.document.write', arguments: { document_id: 'wheel-before', content: 'before cutoff' }, idempotency_key: 'wheel-before-1' }) })
  expect(before.status).toBe(200)
  await page.goto('/')
  await page.getByLabel('One-time session code').fill(runtime.session_code)
  await page.getByRole('button', { name: 'Connect securely' }).click()
  await expect(page.getByRole('heading', { name: 'Runtime overview' })).toBeVisible()
  await expect(page.getByRole('group', { name: 'Grant state distribution' })).toBeVisible()
  const snapshot = await page.evaluate(async () => await (await fetch('/api/snapshot')).json())
  expect(snapshot.grants).toHaveLength(3)
  await page.screenshot({ path: join(runDir, 'screenshots', 'wheel-overview-desktop.png'), animations: 'disabled' })
  await page.locator('.sidebar').getByRole('button', { name: 'Authority explorer', exact: true }).click()
  await expect(page.locator('.grant-node')).toHaveCount(3)
  await page.screenshot({ path: join(runDir, 'screenshots', 'wheel-authority-desktop.png'), animations: 'disabled' })
  await page.locator('.sidebar').getByRole('button', { name: 'Revocations', exact: true }).click()
  await page.getByLabel('Grant to inspect').selectOption(runtime.target_grant_id)
  await page.getByLabel('One-time mutation control code').fill(runtime.control_code)
  await page.getByRole('button', { name: 'Unlock separate control session' }).click()
  await expect(page.getByText(/Separate, short-lived mutation session unlocked/)).toBeVisible()
  await page.getByRole('button', { name: 'Capture impact snapshot' }).click()
  const interleaved = await fetch('http://127.0.0.1:18775/v1/operator/agents', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${runtime.operator_token}` }, body: JSON.stringify({ label: 'wheel-preview-stale-fixture' }) })
  expect(interleaved.status).toBe(201)
  await page.getByRole('button', { name: 'Revoke selected grant' }).click()
  await expect(page.getByText(/Broker state changed after this preview/)).toBeVisible()
  await page.getByRole('button', { name: 'Capture impact snapshot' }).click()
  await page.getByRole('button', { name: 'Revoke selected grant' }).click()
  await expect(page.getByText(/Broker confirmed the authority cutoff/)).toBeVisible()
  const denied = await fetch('http://127.0.0.1:18775/v1/agent/operations', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${runtime.target_token}` }, body: JSON.stringify({ tool_id: 'demo.document.write', arguments: { document_id: 'wheel-after', content: 'denied' }, idempotency_key: 'wheel-after-1' }) })
  expect(denied.status).toBe(403)
  const independent = await fetch('http://127.0.0.1:18775/v1/agent/operations', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${runtime.independent_token}` }, body: JSON.stringify({ tool_id: 'demo.document.write', arguments: { document_id: 'wheel-independent', content: 'survives' }, idempotency_key: 'wheel-independent-1' }) })
  expect(independent.status).toBe(200)
  const finalSnapshot = await page.evaluate(async ids => await (await fetch('/api/snapshot', { cache: 'no-store' })).json().then(data => ({ data, ids })), { target: runtime.target_grant_id, child: runtime.child_grant_id, independent: runtime.independent_grant_id })
  expect(finalSnapshot.data.grants.find((item: { grant_id: string }) => item.grant_id === finalSnapshot.ids.target).display_state).toBe('REVOKED')
  expect(finalSnapshot.data.grants.find((item: { grant_id: string }) => item.grant_id === finalSnapshot.ids.child).display_state).toBe('REVOKED')
  expect(finalSnapshot.data.grants.find((item: { grant_id: string }) => item.grant_id === finalSnapshot.ids.independent).display_state).toBe('ACTIVE')
  expect(finalSnapshot.data.receipts.some((item: { scope: { grant_id: string }; outcome: string }) => item.scope?.grant_id === finalSnapshot.ids.target && item.outcome === 'UNKNOWN')).toBeTruthy()
  expect(finalSnapshot.data.status.effects_total).toBe(snapshot.status.effects_total + 1)
  await page.screenshot({ path: join(runDir, 'screenshots', 'wheel-revocation-impact-desktop.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.waitForTimeout(100)
  const viewport = await page.evaluate(() => ({ width: innerWidth, scroll: document.documentElement.scrollWidth, offenders: Array.from(document.querySelectorAll('*')).map(el => ({ tag: el.tagName, cls: typeof el.className === 'string' ? el.className : '', right: Math.round(el.getBoundingClientRect().right), text: el.textContent?.trim().slice(0,60) })).filter(el => el.right > innerWidth + 2).sort((a,b) => b.right-a.right).slice(0,8) }))
  expect(viewport.scroll, JSON.stringify(viewport.offenders)).toBeLessThanOrEqual(390)
  await page.screenshot({ path: join(runDir, 'screenshots', 'wheel-revocation-impact-mobile.png'), animations: 'disabled' })
  const environment = JSON.parse(await readFile(join(runDir, 'installed-environment.json'), 'utf8')) as { broker_startup_seconds: number; broker_and_console_startup_seconds: number; static_asset_directory: string }
  const nestedAssets = await readdir(join(environment.static_asset_directory, 'assets'))
  const bundles = await Promise.all(nestedAssets.filter(name => name.endsWith('.js') || name.endsWith('.css')).map(async name => ({ name, bytes: (await stat(join(environment.static_asset_directory, 'assets', name))).size })))
  const rssKb = (pid: number) => Number(execFileSync('ps', ['-o', 'rss=', '-p', String(pid)], { encoding: 'utf8' }).trim())
  const browserHeap = await page.evaluate(() => {
    const memory = (performance as Performance & { memory?: { usedJSHeapSize: number; totalJSHeapSize: number; jsHeapSizeLimit: number } }).memory
    return memory ? { usedJSHeapSize: memory.usedJSHeapSize, totalJSHeapSize: memory.totalJSHeapSize, jsHeapSizeLimit: memory.jsHeapSizeLimit } : null
  })
  const runtimeSnapshot = JSON.parse(await readFile(join(runDir, 'runtime.json'), 'utf8')) as { broker_pid: number; console_pid: number }
  const brokerRss = rssKb(runtimeSnapshot.broker_pid)
  const consoleRss = rssKb(runtimeSnapshot.console_pid)
  await writeFile(join(runDir, 'installed-performance.json'), JSON.stringify({
    broker_startup_seconds: environment.broker_startup_seconds,
    broker_and_console_startup_seconds: environment.broker_and_console_startup_seconds,
    broker_rss_kb: brokerRss,
    console_rss_kb: consoleRss,
    broker_and_console_rss_kb: brokerRss + consoleRss,
    browser_heap: browserHeap,
    installed_frontend_asset_total_bytes: (await Promise.all(nestedAssets.filter(name => name.endsWith('.js') || name.endsWith('.css')).map(name => stat(join(environment.static_asset_directory, 'assets', name))))).reduce((sum, item) => sum + item.size, 0),
    bundles,
    note: 'RSS is sampled for the standalone Broker and console server processes; browser heap is Chromium performance.memory and may be absent in non-Chromium engines.',
  }, null, 2) + '\n')
})
