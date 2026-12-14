import { test, expect } from '@playwright/test'
import { execFileSync, spawn, type ChildProcess } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'

const root = resolve('..')
const evidence = process.env.GRANTFENCE_MULTISINK_EVIDENCE
  ?? resolve(root, 'artifacts/2026-12-14-final-gate/multisink-browser')
const runtimeFile = resolve(evidence, 'runtime.json')
const spawnedSinks: ChildProcess[] = []

test.afterEach(() => {
  for (const child of spawnedSinks.splice(0)) {
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM')
  }
})

async function brokerPost(endpoint: string, token: string, route: string,
  body: Record<string, unknown>) {
  const response = await fetch(`${endpoint}${route}`, { method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body) })
  return { status: response.status, data: await response.json() }
}

async function remoteReservationCount(endpoint: string, token: string) {
  const response = await fetch(`${endpoint}/v1/operator/console-snapshot`, {
    headers: { Authorization: `Bearer ${token}`, Accept: 'application/json' },
  })
  expect(response.status).toBe(200)
  return Number((await response.json()).status.remote_reservations_total)
}

async function cooperativeCall(endpoint: string, token: string,
  route: { tool_id: string; descriptor_hash: string; arguments: Record<string, string> },
  key: string) {
  const queued = await brokerPost(endpoint, token, '/v1/agent/remote-dispatches', {
    arguments: route.arguments, idempotency_key: key, tool_id: route.tool_id,
    descriptor_hash: route.descriptor_hash,
  })
  expect(queued.status).toBe(201)
  const jobId = queued.data.job_id as string
  const reserved = await brokerPost(endpoint, token,
    `/v1/agent/remote-dispatches/jobs/${jobId}/reserve`, { lease_seconds: 5 })
  expect(reserved.status).toBe(200)
  const dispatchId = reserved.data.dispatch_id as string
  expect((await brokerPost(endpoint, token,
    `/v1/agent/remote-dispatches/jobs/${jobId}/inflight`, { dispatch_id: dispatchId })).status).toBe(200)
  const committed = await brokerPost(endpoint, token,
    `/v1/agent/remote-dispatches/jobs/${jobId}/cooperative-commit`, { dispatch_id: dispatchId })
  expect(committed.status).toBe(200)
  expect(committed.data.state).toBe('COMMITTED')
  return jobId
}

async function startSink(runtime: any): Promise<ChildProcess> {
  const [sink] = runtime.sinks.filter((item: any) => item.sink_id === 'browser-sink-1')
  const child = spawn(runtime.python, ['-m', 'grantfence.remote_fence', 'serve',
    '--database', sink.database, '--sink-id', sink.sink_id, '--key-file', sink.key_file,
    '--port', String(sink.port), '--broker-id', runtime.broker_id], { cwd: root, stdio: 'ignore' })
  spawnedSinks.push(child)
  for (let count = 0; count < 150; count++) {
    if (child.exitCode !== null) throw new Error('Recovered sink process exited during startup')
    try {
      const response = await fetch(`${sink.endpoint}/healthz`)
      if (response.ok) return child
    } catch { /* wait for the owned loopback process to bind */ }
    await new Promise(resolve => setTimeout(resolve, 20))
  }
  child.kill('SIGTERM')
  throw new Error('Recovered sink did not become ready')
}

test('live two-sink closure recovery and current-enforcement rollback view', async ({ page }) => {
  await mkdir(resolve(evidence, 'screenshots'), { recursive: true })
  await page.addInitScript(() => localStorage.setItem('gf-refresh-seconds', '0'))
  const runtime = JSON.parse(await readFile(runtimeFile, 'utf8')) as any
  let recoveredSink: ChildProcess | undefined
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Connect to your Broker' })).toBeVisible()
  await page.getByLabel('One-time session code').fill(runtime.session_code)
  await page.getByRole('button', { name: 'Connect securely' }).click()
  await expect(page.getByRole('heading', { name: 'Runtime overview' })).toBeVisible()

  const targetEffects = []
  for (const [index, route] of runtime.routes.entries()) {
    targetEffects.push(await cooperativeCall(runtime.broker_endpoint,
      runtime.target_token, route, `browser-target-before-${index}`))
  }
  expect(targetEffects).toHaveLength(2)
  // Refresh after out-of-band protected work so the preview is based on the
  // latest Broker sequence; stale previews must be refused by design.
  await page.getByRole('button', { name: 'Refresh' }).click()
  await expect.poll(async () => (await page.evaluate(async () =>
    Number((await (await fetch('/api/snapshot', { cache: 'no-store' })).json()).snapshot_seq)))
    .toBeGreaterThan(0))
  execFileSync(runtime.python, ['-c',
    'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()',
    runtime.sinks[1].database, runtime.rollback_snapshot], { stdio: 'ignore' })
  process.kill(runtime.sinks[1].pid, 'SIGTERM')

  await page.locator('.sidebar').getByRole('button', { name: 'Revocations', exact: true }).click()
  await page.getByLabel('Grant to inspect').selectOption(runtime.target_grant_id)
  await page.getByLabel('One-time mutation control code').fill(runtime.control_code)
  await page.getByRole('button', { name: 'Unlock separate control session' }).click()
  await expect(page.getByText(/Separate, short-lived mutation session unlocked/)).toBeVisible()
  await page.getByRole('button', { name: 'Capture impact snapshot' }).click()
  await page.getByRole('button', { name: 'Revoke selected grant' }).click()
  await expect(page.getByText(/Closure receipt: UNKNOWN/)).toBeVisible()
  const partial = await page.evaluate(async () => await (await fetch('/api/snapshot', { cache: 'no-store' })).json())
  const partialReceipt = partial.receipts.find((receipt: any) => receipt.scope?.grant_id === runtime.target_grant_id)
  expect(partialReceipt.outcome).toBe('UNKNOWN')
  expect(partialReceipt.cooperative_fences.find((item: any) => item.sink_id === 'browser-sink-0').state).toBe('ACKNOWLEDGED')
  expect(partialReceipt.cooperative_fences.find((item: any) => item.sink_id === 'browser-sink-1').state).toBe('PENDING')
  const reservationsBeforeDeniedCall = await remoteReservationCount(
    runtime.broker_endpoint, runtime.operator_token)
  const denied = await brokerPost(runtime.broker_endpoint, runtime.target_token,
    '/v1/agent/remote-dispatches', { arguments: runtime.routes[0].arguments,
      idempotency_key: 'browser-target-after-revoke', tool_id: runtime.routes[0].tool_id,
      descriptor_hash: runtime.routes[0].descriptor_hash })
  expect(denied.status).toBe(403)
  expect(denied.data.error.code).toBe('AUTHORITY_REVOKED')
  const reservationsAfterDeniedCall = await remoteReservationCount(
    runtime.broker_endpoint, runtime.operator_token)
  expect(reservationsAfterDeniedCall).toBe(reservationsBeforeDeniedCall)

  await page.locator('.sidebar').getByRole('button', { name: 'Receipts & evidence', exact: true }).click()
  await page.locator('.receipt-card.unknown').first().click()
  await expect(page.getByLabel('Record details')).toContainText('browser-sink-1')
  await expect(page.getByLabel('Record details')).toContainText('PENDING')
  await page.screenshot({ path: resolve(evidence, 'screenshots', 'partial-unknown.png'), fullPage: true })
  await page.getByRole('button', { name: 'Close detail panel' }).click()

  recoveredSink = await startSink(runtime)
  const reconciliation = await brokerPost(runtime.broker_endpoint, runtime.operator_token,
    '/v1/operator/cooperative-fences/sync', { revocation_id: partialReceipt.revocation_id, force: true })
  expect(reconciliation.status).toBe(200)
  expect(reconciliation.data.remaining).toBe(0)
  const current = await brokerPost(runtime.broker_endpoint, runtime.operator_token,
    '/v1/operator/current-enforcement/verify', { revocation_id: partialReceipt.revocation_id })
  expect(current.status).toBe(200)
  expect(current.data.verified).toBe(2)

  const afterRevoke = await cooperativeCall(runtime.broker_endpoint,
    runtime.independent_token, runtime.routes[0], 'browser-independent-after-revoke')
  expect(afterRevoke).toBeTruthy()
  const mixed = await brokerPost(runtime.broker_endpoint, runtime.operator_token,
    '/v1/operator/revocations', { grant_id: runtime.mixed_grant_id,
      reason: 'browser mixed profile', expected_snapshot_seq: null })
  expect(mixed.status).toBe(201)
  expect(mixed.data.outcome).toBe('UNKNOWN')
  await brokerPost(runtime.broker_endpoint, runtime.operator_token,
    '/v1/operator/current-enforcement/verify', { revocation_id: null })

  await page.getByRole('button', { name: 'Refresh' }).click()
  const afterRecovery = await page.evaluate(async () => await (await fetch('/api/snapshot', { cache: 'no-store' })).json())
  expect(afterRecovery.receipts.some((receipt: any) => receipt.revocation_id === partialReceipt.revocation_id
    && receipt.outcome === 'UNKNOWN')).toBeTruthy()
  expect(afterRecovery.receipts.find((receipt: any) => receipt.revocation_id === partialReceipt.revocation_id
    && receipt.revision === Math.max(...afterRecovery.receipts.filter((item: any) =>
      item.revocation_id === partialReceipt.revocation_id).map((item: any) => item.revision))).outcome).toBe('CLOSED')
  expect(afterRecovery.receipts.find((receipt: any) => receipt.scope?.grant_id === runtime.mixed_grant_id).outcome).toBe('UNKNOWN')
  expect(afterRecovery.cooperative_closure.current_enforcement
    .filter((item: any) => item.revocation_id === partialReceipt.revocation_id)
    .every((item: any) => item.state === 'VERIFIED')).toBeTruthy()
  await expect(page.getByText('Current cooperative enforcement')).toBeVisible()
  await expect(page.getByText('VERIFIED', { exact: false }).first()).toBeVisible()
  await page.screenshot({ path: resolve(evidence, 'screenshots', 'recovered-scoped-closed.png'), fullPage: true })
  // Preserve independent post-fence sink snapshots before the intentional rollback.
  const auditSinks = resolve(evidence, 'audit-sinks')
  await mkdir(auditSinks, { recursive: true })
  for (const [index, sink] of runtime.sinks.entries()) {
    execFileSync(runtime.python, ['-c',
      'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()',
      sink.database, resolve(auditSinks, `sink-${index}.sqlite3`)], { stdio: 'ignore' })
  }

  recoveredSink.kill('SIGTERM')
  await new Promise<void>(resolve => recoveredSink?.once('exit', () => resolve()))
  execFileSync(runtime.python, ['-c',
    'from pathlib import Path; import shutil,sys; p=Path(sys.argv[1]); Path(str(p)+"-wal").unlink(missing_ok=True); Path(str(p)+"-shm").unlink(missing_ok=True); shutil.copy2(sys.argv[2],p)',
    runtime.sinks[1].database, runtime.rollback_snapshot], { stdio: 'ignore' })
  recoveredSink = await startSink(runtime)
  const rollback = await brokerPost(runtime.broker_endpoint, runtime.operator_token,
    '/v1/operator/current-enforcement/verify', { revocation_id: partialReceipt.revocation_id })
  expect(rollback.status).toBe(200)
  expect(rollback.data.mismatch).toBe(1)
  await page.getByRole('button', { name: 'Refresh' }).click()
  const afterRollback = await page.evaluate(async () => await (await fetch('/api/snapshot', { cache: 'no-store' })).json())
  expect(afterRollback.receipts.find((receipt: any) => receipt.revocation_id === partialReceipt.revocation_id
    && receipt.outcome === 'CLOSED')).toBeTruthy()
  expect(afterRollback.cooperative_closure.current_enforcement.find((item: any) =>
    item.revocation_id === partialReceipt.revocation_id && item.sink_id === 'browser-sink-1').state).toBe('MISMATCH')
  await expect(page.getByText('MISMATCH', { exact: false }).first()).toBeVisible()
  await page.screenshot({ path: resolve(evidence, 'screenshots', 'historical-closed-current-mismatch.png'), fullPage: true })
  const wheelPath = process.env.GF_INSTALLED_WHEEL!
  const wheelSha256 = createHash('sha256').update(await readFile(wheelPath)).digest('hex')
  const targetHistory = afterRecovery.receipts
    .filter((receipt: any) => receipt.revocation_id === partialReceipt.revocation_id)
    .sort((left: any, right: any) => left.revision - right.revision)
    .map((receipt: any) => ({ revision: receipt.revision, outcome: receipt.outcome }))
  await writeFile(resolve(evidence, 'browser-observations.json'), JSON.stringify({
    candidate_wheel_sha256: wheelSha256,
    operator_revoke_used_control_center: true,
    agent_a_authorized_calls_before_revoke: targetEffects.length,
    agent_a_post_revoke_admission: { status: denied.status, code: denied.data.error.code },
    remote_reservations_before_denied_call: reservationsBeforeDeniedCall,
    remote_reservations_after_denied_call: reservationsAfterDeniedCall,
    agent_b_authorized_effect_after_revoke: Boolean(afterRevoke),
    target_history_at_recovery: targetHistory,
    independent_sinks_verified_at_recovery: current.data.verified,
    current_sink_mismatch_after_deliberate_rollback: rollback.data.mismatch,
    notes: [
      'Sink databases were copied independently after CLOSED and before the deliberate sink-1 rollback.',
      'The final mismatch is the expected current-enforcement observation after that rollback; it does not erase historical receipt revisions.',
      'Generic external MCP effects remain UNKNOWN unless a sink contract supplies trusted terminal evidence.',
    ],
  }, null, 2) + '\n')
  const auditBroker = resolve(evidence, 'audit-broker')
  await mkdir(auditBroker, { recursive: true })
  execFileSync(runtime.python, ['-c',
    'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()',
    resolve(runtime.state_dir, 'grantfence.sqlite3'), resolve(auditBroker, 'grantfence.sqlite3')],
    { stdio: 'ignore' })
  recoveredSink.kill('SIGTERM')
  recoveredSink = undefined
})
