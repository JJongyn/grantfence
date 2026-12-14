import { Component, lazy, Suspense, useEffect, useMemo, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { flexRender, getCoreRowModel, getFilteredRowModel, getSortedRowModel, useReactTable, type ColumnDef, type SortingState } from '@tanstack/react-table'
import type { Edge, Node, NodeProps, NodeTypes } from '@xyflow/react'
import { Activity, AlertCircle, BadgeCheck, Bot, Boxes, ChevronDown, ChevronRight, CircleHelp, Command, Database, FileCheck2, Fingerprint, Globe2, KeyRound, LayoutDashboard, ListFilter, LockKeyhole, Menu, Moon, MoreHorizontal, Network, PanelLeftClose, PanelLeftOpen, RefreshCw, Search, Settings2, Shield, ShieldAlert, ShieldCheck, Sun, Terminal, Workflow, X } from 'lucide-react'
import { Button } from './components/ui/button'
import type { Grant, Operation, Snapshot, ToolRoute } from './types'

const GrantStateChart = lazy(() => import('./components/GrantStateChart'))
type FlowLibrary = typeof import('@xyflow/react')

type PageId = 'overview' | 'agents' | 'authority' | 'operations' | 'revocations' | 'receipts' | 'replay' | 'integrations' | 'settings'
type Mode = 'live' | 'demo'
type PanelSelection = { kind: 'grant'; id: string } | { kind: 'agent'; id: string } | { kind: 'operation'; id: string } | { kind: 'receipt'; id: string } | { kind: 'revocation'; id: string } | null

const nav: { id: PageId; label: string; icon: typeof Activity; group: 'Workspace' | 'Operate' | 'System' }[] = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard, group: 'Workspace' },
  { id: 'agents', label: 'Agents', icon: Bot, group: 'Workspace' },
  { id: 'authority', label: 'Authority explorer', icon: Network, group: 'Workspace' },
  { id: 'operations', label: 'Operations', icon: Workflow, group: 'Operate' },
  { id: 'revocations', label: 'Revocations', icon: ShieldAlert, group: 'Operate' },
  { id: 'receipts', label: 'Receipts & evidence', icon: FileCheck2, group: 'Operate' },
  { id: 'replay', label: 'Incident replay', icon: Activity, group: 'Operate' },
  { id: 'integrations', label: 'Integrations', icon: Boxes, group: 'System' },
  { id: 'settings', label: 'Settings & diagnostics', icon: Settings2, group: 'System' },
]

const now = Date.now() / 1000
const demoSnapshot: Snapshot = {
  schema_version: 1,
  source: 'Synthetic Demo Mode fixture — not connected to the Broker',
  observed_at: now,
  runtime: { grantfence_version: '0.0.1a0', database_schema_version: 6, database_journal_mode: 'wal', transport: 'loopback HTTP broker (simulated)' },
  status: { agents: 3, active_grants: 2, revoked_grants: 1, expired_grants: 0, operations_total: 4, effects_total: 2, remote_reservations_total: 1, ambiguous_remote_dispatches: 1 },
  agents: [
    { principal_id: 'ag-7f3c9e1a-44b2-4a91-a7b8-21fe0190a531', status: 'ACTIVE', grant_count: 2 },
    { principal_id: 'ag-94b820d2-218d-4a66-8804-761302ca2e21', status: 'ACTIVE', grant_count: 1 },
    { principal_id: 'ag-109c4dfe-0138-4204-9b16-03a8ba627c81', status: 'ACTIVE', grant_count: 1 },
  ],
  grants: [
    { grant_id: 'gf-21a37e51-2732-40b8-8e35-151c39ac218a', run_id: 'run-201', subject_principal: 'ag-7f3c9e1a-44b2-4a91-a7b8-21fe0190a531', parent_id: null, scopes: ['docs.read', 'docs.write'], epoch: 2, expires_at: now + 23000, state: 'ACTIVE', display_state: 'ACTIVE', issued_seq: 20, revoked_seq: null, principal_status: 'ACTIVE' },
    { grant_id: 'gf-b104a24d-82ec-4911-8cbe-193b52c37658', run_id: 'run-201', subject_principal: 'ag-94b820d2-218d-4a66-8804-761302ca2e21', parent_id: 'gf-21a37e51-2732-40b8-8e35-151c39ac218a', scopes: ['docs.read'], epoch: 1, expires_at: now + 17500, state: 'ACTIVE', display_state: 'ACTIVE', issued_seq: 24, revoked_seq: null, principal_status: 'ACTIVE' },
    { grant_id: 'gf-8c2631cd-aab4-48d5-a25b-08ea69d29bc9', run_id: 'run-202', subject_principal: 'ag-109c4dfe-0138-4204-9b16-03a8ba627c81', parent_id: null, scopes: ['docs.read'], epoch: 1, expires_at: now + 86000, state: 'ACTIVE', display_state: 'ACTIVE', issued_seq: 17, revoked_seq: null, principal_status: 'ACTIVE' },
    { grant_id: 'gf-60dbe9f4-a9ad-40f9-96b0-07d9289a5a11', run_id: 'run-199', subject_principal: 'ag-7f3c9e1a-44b2-4a91-a7b8-21fe0190a531', parent_id: null, scopes: ['remote.document.write'], epoch: 2, expires_at: now + 6400, state: 'REVOKED', display_state: 'REVOKED', issued_seq: 13, revoked_seq: 31, principal_status: 'ACTIVE' },
  ],
  tools: [
    { tool_id: 'docs.read', effect_class: 'read', route_kind: 'mcp_stdio', route_revision: 3, schema_hash: 'b841b2a3a0e1' },
    { tool_id: 'docs.write', effect_class: 'write', route_kind: 'mcp_stdio', route_revision: 2, schema_hash: '74fbdca8842d' },
    { tool_id: 'remote.document.write', effect_class: 'write', route_kind: 'mcp_stdio', route_revision: 1, schema_hash: '0aa2d231c163' },
  ],
  operations: [
    { operation_id: 'op-74a290fe-8873-4f9f-b423-ddc98596bb12', grant_id: 'gf-21a37e51-2732-40b8-8e35-151c39ac218a', tool_id: 'docs.write', state: 'COMMITTED', admitted_seq: 26, terminal_seq: 27 },
    { operation_id: 'op-b089bf6e-824c-4b05-89d0-98432df4a2e1', grant_id: 'gf-b104a24d-82ec-4911-8cbe-193b52c37658', tool_id: 'docs.read', state: 'COMMITTED', admitted_seq: 28, terminal_seq: 28 },
    { operation_id: 'op-d51f123c-483e-4f36-82e1-8039a6f10ff2', grant_id: 'gf-60dbe9f4-a9ad-40f9-96b0-07d9289a5a11', tool_id: 'remote.document.write', state: 'FENCED', admitted_seq: 30, terminal_seq: null },
    { operation_id: 'op-5d036838-0ee1-4b65-82dc-078728753c78', grant_id: 'gf-8c2631cd-aab4-48d5-a25b-08ea69d29bc9', tool_id: 'docs.read', state: 'COMMITTED', admitted_seq: 32, terminal_seq: 32 },
  ],
  dispatches: [{ dispatch_id: 'dispatch-a10c4414-664b-4494-b8ca-91b915117246', grant_id: 'gf-60dbe9f4-a9ad-40f9-96b0-07d9289a5a11', tool_id: 'remote.document.write', state: 'AMBIGUOUS', reserve_seq: 29, evidence_id: null }],
  receipts: [{ receipt_id: 'rcpt-0c805238-9928-42ef-ad16-e5ec89f62182', revocation_id: 'rev-20d9407c-44f9-447c-859e-e047b6f9083e', revision: 1, outcome: 'UNKNOWN', created_seq: 34, cutoff_seq: 31, scope: { grant_id: 'gf-60dbe9f4-a9ad-40f9-96b0-07d9289a5a11', descendants: [] }, reason_codes: ['DISPATCH_AMBIGUOUS', 'EVIDENCE_MISSING'], obligations: { external_effect_resolution: 'unknown', remote_dispatches_fenced: false }, dimensions: { broker_enforced: 'verified', closure_evidence: 'unknown' }, historical_effect_counts: { before: 0, after: 0 } }],
  revocations: [{ revocation_id: 'rev-20d9407c-44f9-447c-859e-e047b6f9083e', grant_id: 'gf-60dbe9f4-a9ad-40f9-96b0-07d9289a5a11', target_epoch: 2, cutoff_seq: 31, requested_at: now - 1800, subject_principal: 'ag-7f3c9e1a-44b2-4a91-a7b8-21fe0190a531', parent_id: null }],
  queue_obligations: [{ state: 'AMBIGUOUS', count: 1 }],
  events: [
    { seq: 26, kind: 'EFFECT_COMMITTED', subject_id: 'op-74a290fe-8873-4f9f-b423-ddc98596bb12', created_at: now - 900 },
    { seq: 28, kind: 'OPERATION_ADMITTED', subject_id: 'gf-b104a24d-82ec-4911-8cbe-193b52c37658', created_at: now - 620 },
    { seq: 29, kind: 'REMOTE_DISPATCH_RESERVED', subject_id: 'dispatch-a10c4414-664b-4494-b8ca-91b915117246', created_at: now - 510 },
    { seq: 31, kind: 'GRANT_REVOKED', subject_id: 'gf-60dbe9f4-a9ad-40f9-96b0-07d9289a5a11', created_at: now - 470 },
    { seq: 34, kind: 'CLOSURE_RECEIPT_CREATED', subject_id: 'rcpt-0c805238-9928-42ef-ad16-e5ec89f62182', created_at: now - 455 },
  ],
}

function ChartFallback() {
  const [slow, setSlow] = useState(false)
  useEffect(() => { const timer = window.setTimeout(() => setSlow(true), 7000); return () => window.clearTimeout(timer) }, [])
  return <div className="chart-loading" role="status">{slow ? <>Grant chart is taking longer than expected. <button onClick={() => window.location.reload()}>Reload interface</button></> : <><span className="skeleton-line"/>Loading grant state…</>}</div>
}

class ChartBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() { return this.state.failed ? <div className="chart-loading" role="alert">Grant chart could not load. <button onClick={() => window.location.reload()}>Reload interface</button></div> : this.props.children }
}

async function fetchSnapshot(): Promise<Snapshot> {
  let response: Response
  try { response = await fetch('/api/snapshot', { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(6000) }) }
  catch (error) {
    if (error instanceof DOMException && error.name === 'TimeoutError') throw new Error('Broker snapshot timed out after 6 seconds.')
    throw error
  }
  if (!response.ok) {
    const error = new Error(response.status === 401 ? 'Operator session required' : `Broker unavailable (${response.status})`)
    Object.assign(error, { status: response.status })
    throw error
  }
  return response.json() as Promise<Snapshot>
}

function shortId(value: string, size = 8) { return value.length > size * 2 + 1 ? `${value.slice(0, size)}…${value.slice(-4)}` : value }
function humanize(value: string) { return value.toLowerCase().replaceAll('_', ' ').replaceAll('.', ' · ').replace(/\b\w/g, x => x.toUpperCase()) }
function dateTime(value?: number | null) { return value ? new Date(value * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : 'Not recorded' }
function relativeTime(value?: number | null) {
  if (!value) return 'Not recorded'
  const seconds = Math.round(Date.now() / 1000 - value)
  if (seconds < 60) return `${Math.max(0, seconds)} sec ago`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} hr ago`
  return `${Math.floor(seconds / 86400)} days ago`
}
function descendantsOf(grants: Grant[], id: string) {
  const found = new Set<string>([id]); let changed = true
  while (changed) { changed = false; for (const grant of grants) if (grant.parent_id && found.has(grant.parent_id) && !found.has(grant.grant_id)) { found.add(grant.grant_id); changed = true } }
  found.delete(id); return found
}
function latestReceipts(receipts: Snapshot['receipts']) {
  const seen = new Set<string>()
  return receipts.filter(receipt => { if (seen.has(receipt.revocation_id)) return false; seen.add(receipt.revocation_id); return true })
}

function StatusBadge({ state }: { state: string }) {
  const normalized = state.toUpperCase()
  const cls = normalized === 'ACTIVE' || normalized === 'COMMITTED' || normalized === 'CLOSED' ? 'good'
    : normalized === 'REVOKED' || normalized === 'FENCED' ? 'muted'
      : normalized === 'EXPIRED' || normalized === 'PARTIAL' ? 'warn' : 'unknown'
  return <span className={`status-badge ${cls}`}><i />{humanize(normalized)}</span>
}

function SectionTitle({ eyebrow, title, description, right }: { eyebrow?: string; title: string; description?: string; right?: ReactNode }) {
  return <div className="section-title"><div>{eyebrow && <div className="eyebrow">{eyebrow}</div>}<h1>{title}</h1>{description && <p>{description}</p>}</div>{right && <div className="section-title-right">{right}</div>}</div>
}

function EmptyState({ icon: Icon = CircleHelp, title, text }: { icon?: typeof CircleHelp; title: string; text: string }) {
  return <div className="empty-state"><div className="empty-icon"><Icon size={19} /></div><h3>{title}</h3><p>{text}</p></div>
}

function Metric({ label, value, hint, icon: Icon, tone = 'mint' }: { label: string; value: number | string; hint: string; icon: typeof Activity; tone?: string }) {
  return <div className="metric-card"><div className="metric-top"><span>{label}</span><span className={`metric-icon ${tone}`}><Icon size={17} /></span></div><strong>{value}</strong><small>{hint}</small></div>
}

function Overview({ data, open, navigate, mode }: { data: Snapshot; open: (selection: PanelSelection) => void; navigate: (page: PageId) => void; mode: Mode }) {
  const recent = [...data.events].sort((a, b) => b.created_at - a.created_at).slice(0, 6)
  const cooperative = data.cooperative_closure
  const verifiedCooperativeReceipts = data.receipts.filter(r => r.external_closure === 'SCOPED_VERIFIED').length
  const chart = [
    { name: 'Active', value: data.status.active_grants ?? 0, fill: '#73ddb1' },
    { name: 'Revoked', value: data.status.revoked_grants ?? 0, fill: '#77847f' },
    { name: 'Expired', value: data.status.expired_grants ?? 0, fill: '#e9b86b' },
  ]
  return <>
    <SectionTitle eyebrow="Workspace / Overview" title="Runtime overview" description={mode === 'demo' ? 'Synthetic interface fixture · isolated from live Broker data.' : 'Authority and execution state from the connected local Broker.'} right={<span className="live-sync"><span className="pulse-dot" />Snapshot · {relativeTime(data.observed_at)}</span>} />
    <div className="metric-grid">
      <Metric label="Agent identities" value={data.status.agents ?? data.agents.length} hint="Distinct registered principals" icon={Bot} />
      <Metric label="Active grants" value={data.status.active_grants ?? 0} hint="Currently within expiry" icon={KeyRound} />
      <Metric label="Revoked grants" value={data.status.revoked_grants ?? 0} hint="Cutoff is enforced by Broker" icon={ShieldCheck} tone="slate" />
      <Metric label="Unresolved remote" value={data.status.ambiguous_remote_dispatches ?? 0} hint="Ambiguous dispatches · not a closure verdict" icon={AlertCircle} tone="amber" />
    </div>
    <div className="overview-grid">
      <section className="panel grant-health"><div className="panel-heading"><div><h2>Grant state</h2><p>Current registry snapshot · no historical trend implied</p></div><span className="subtle-count">{data.grants.length} shown</span></div>
        {data.grants.length ? <ChartBoundary><Suspense fallback={<ChartFallback/>}><GrantStateChart data={chart} /></Suspense></ChartBoundary> : <EmptyState icon={KeyRound} title="No grants yet" text="Grants will appear after an operator creates an agent run." />}
      </section>
      <section className="panel obligations-panel"><div className="panel-heading"><div><h2>Closure posture</h2><p>External work is reported independently from revocation.</p></div><FileCheck2 size={18} className="icon-muted" /></div>
        <div className="closure-summary"><div className="closure-symbol"><CircleHelp size={19} /></div><div><strong>{data.receipts.some(r => r.outcome === 'UNKNOWN') ? 'Unknown effects need review' : data.receipts.length ? 'Review available receipts' : 'No closure receipts'}</strong><p>Unknown means terminal external evidence is unavailable.</p></div></div>
        <div className="obligation-list">{data.queue_obligations.length ? data.queue_obligations.map(item => <div key={item.state}><span>{humanize(item.state)} obligations</span><strong>{item.count}</strong></div>) : <div><span>Pending queue obligations</span><strong>0</strong></div>}<div><span>Remote reservations</span><strong>{data.status.remote_reservations_total ?? 0}</strong></div><div><span>Local transactional effects</span><strong>{data.status.effects_total ?? 0}</strong></div></div>
        {cooperative && <><div className="obligation-list"><div><span>Cooperative local sinks</span><strong>{cooperative.trusted_sinks}</strong></div><div><span>Bound routes</span><strong>{cooperative.routes.length}</strong></div><div><span>Fence requests pending</span><strong>{cooperative.fences_by_state.PENDING ?? 0}</strong></div><div><span>Fence requests confirmed</span><strong>{cooperative.fences_by_state.ACKNOWLEDGED ?? 0}</strong></div><div><span>Scoped remote closures verified</span><strong>{verifiedCooperativeReceipts}</strong></div></div><p className="scope-note"><Shield size={14} /> {cooperative.scope}. Generic MCP effects remain outside this closure profile.</p></>}
        <p className="scope-note"><Shield size={14} /> Local effect count is transaction-backed; remote observations are evidence records and may remain unordered.</p>
      </section>
    </div>
    <div className="lower-grid">
      <section className="panel"><div className="panel-heading"><div><h2>Recent activity</h2><p>Latest retained Broker events · newest first</p></div><button className="link-button" onClick={() => navigate('operations')}>View operations <ChevronRight size={14} /></button></div>
        {recent.length ? <div className="activity-list">{recent.map(event => { const revocation = data.revocations.find(row => row.grant_id === event.subject_id || row.revocation_id === event.subject_id); const operation = data.operations.find(row => row.operation_id === event.subject_id); return <button className="activity-row" key={event.seq} onClick={() => revocation ? open({ kind: 'revocation', id: revocation.revocation_id }) : operation ? open({ kind: 'operation', id: operation.operation_id }) : navigate('operations')}><span className={`activity-icon ${event.kind.includes('REVOK') ? 'warning' : ''}`}><Activity size={15} /></span><span className="activity-text"><strong>{humanize(event.kind)}</strong><small>{shortId(event.subject_id, 10)} · sequence {event.seq}</small></span><time>{relativeTime(event.created_at)}</time></button>})}</div> : <EmptyState icon={Activity} title="No recent activity" text="Events will show here as the Broker records work." />}
      </section>
      <section className="panel"><div className="panel-heading"><div><h2>Authority at a glance</h2><p>Active grant scopes currently registered</p></div><button className="link-button" onClick={() => navigate('authority')}>Explore graph <ChevronRight size={14} /></button></div>
        {data.grants.filter(g => g.display_state === 'ACTIVE').slice(0, 5).map(grant => <button className="grant-mini-row" key={grant.grant_id} onClick={() => open({ kind: 'grant', id: grant.grant_id })}><span className="grant-mini-icon"><KeyRound size={14} /></span><span><strong>{shortId(grant.grant_id, 9)}</strong><small>{grant.scopes.length} scopes · {grant.parent_id ? `delegated from ${shortId(grant.parent_id)}` : 'independent grant'}</small></span><StatusBadge state={grant.display_state} /></button>)}
        {!data.grants.some(g => g.display_state === 'ACTIVE') && <EmptyState icon={KeyRound} title="No active authority" text="There are no currently active grants in this snapshot." />}
      </section>
    </div>
  </>
}

function AgentsPage({ data, open }: { data: Snapshot; open: (selection: PanelSelection) => void }) {
  const [search, setSearch] = useState(''); const [stateFilter, setStateFilter] = useState('ALL'); const [sortBy, setSortBy] = useState('id')
  const agents = data.agents.filter(agent => (!search || `${agent.principal_id} ${agent.display_name ?? ''} ${agent.description ?? ''}`.toLowerCase().includes(search.toLowerCase())) && (stateFilter === 'ALL' || agent.status === stateFilter)).sort((a, b) => sortBy === 'grants' ? b.grant_count - a.grant_count : (a.display_name || a.principal_id).localeCompare(b.display_name || b.principal_id))
  return <><SectionTitle eyebrow="Workspace / Identities" title="Agents" description="Agent principals and their authority are tracked separately. No credential values are shown." right={<span className="subtle-count">{agents.length} identities</span>} />
    <div className="toolbar"><label className="search-field"><Search size={16} /><input aria-label="Search agents" placeholder="Search agent ID…" value={search} onChange={e => setSearch(e.target.value)} /></label><label className="select-filter"><ListFilter size={15} /><span className="sr-only">Agent status</span><select aria-label="Filter agents by status" value={stateFilter} onChange={e => setStateFilter(e.target.value)}><option value="ALL">All statuses</option><option value="ACTIVE">Active</option><option value="DISABLED">Disabled</option></select></label><label className="select-filter"><span className="sr-only">Sort agents</span><select aria-label="Sort agents" value={sortBy} onChange={e => setSortBy(e.target.value)}><option value="id">Sort: ID</option><option value="grants">Sort: grants</option></select></label></div>
    <section className="panel table-panel"><div className="data-table agents-table"><div className="table-head agent-head"><span>IDENTITY</span><span>STATUS</span><span>GRANTS</span><span>ACTIVE SCOPES</span><span /></div>
      {agents.map(agent => { const grants = data.grants.filter(g => g.subject_principal === agent.principal_id); const activeScopes = [...new Set(grants.filter(g => g.display_state === 'ACTIVE').flatMap(g => g.scopes))]; return <button className="table-row agent-row" key={agent.principal_id} onClick={() => open({ kind: 'agent', id: agent.principal_id })}><span className="identity-cell"><span className="avatar"><Bot size={17} /></span><span title={agent.principal_id}><strong>{agent.display_name || shortId(agent.principal_id, 12)}</strong><small>{agent.display_name ? `${shortId(agent.principal_id, 12)} · ` : ''}Principal · {agent.status.toLowerCase()}</small></span></span><span><StatusBadge state={agent.status} /></span><span className="number-cell">{agent.grant_count}</span><span className="scope-chips">{activeScopes.length ? activeScopes.slice(0, 3).map(scope => <i key={scope}>{scope}</i>) : <small className="quiet">No active scopes</small>}{activeScopes.length > 3 && <i>+{activeScopes.length - 3}</i>}</span><ChevronRight size={16} className="row-chevron" /></button> })}
      {!agents.length && <EmptyState icon={Bot} title="No matching identities" text="Try a different identifier or clear the search." />}
    </div></section><p className="footnote"><Fingerprint size={14} /> Principal identifiers are stable IDs. No configured display-name field exists in this Broker snapshot.</p>
  </>
}

function makeGrantNode(Flow: FlowLibrary) {
  return function GrantNode({ data, selected }: NodeProps<Node<{ grant: Grant; parentMissing: boolean; highlighted: boolean }>>) {
    const grant = data.grant
    return <div className={`grant-node ${grant.display_state.toLowerCase()} ${selected ? 'selected' : ''} ${data.highlighted ? 'lineage-highlight' : ''}`}>
      <Flow.Handle type="target" position={Flow.Position.Left} />
      <div className="grant-node-top"><span className={`node-state-dot ${grant.display_state.toLowerCase()}`} /><strong>{shortId(grant.grant_id, 9)}</strong><MoreHorizontal size={15} /></div>
      <div className="grant-node-owner">{shortId(grant.subject_principal, 10)}</div><div className="grant-node-kind">{grant.parent_id ? (data.parentMissing ? 'Parent not in snapshot' : 'Delegated grant') : 'Independent root'}</div><div className="grant-node-scopes">{grant.scopes.slice(0, 2).map(scope => <span key={scope}>{scope}</span>)}{grant.scopes.length > 2 && <span>+{grant.scopes.length - 2}</span>}</div>
      <Flow.Handle type="source" position={Flow.Position.Right} />
    </div>
  }
}

function layoutGraph(grants: Grant[], lineageGrants: Grant[], selectedId: string | null, knownGrantIds: Set<string>): { nodes: Node[]; edges: Edge[]; warnings: string[] } {
  const byId = new Map(grants.map(g => [g.grant_id, g]))
  const warnings: string[] = []
  const depth = new Map<string, number>()
  const visiting = new Set<string>()
  const stack: string[] = []
  const invalidCycleNodes = new Set<string>()
  const getDepth = (id: string): number => {
    if (depth.has(id)) return depth.get(id)!
    if (visiting.has(id)) {
      warnings.push(`Cycle detected at ${shortId(id)}; relationship edges omitted.`)
      for (const member of stack.slice(stack.indexOf(id))) invalidCycleNodes.add(member)
      return 0
    }
    visiting.add(id); stack.push(id)
    const grant = byId.get(id)!
    let result = 0
    if (grant.parent_id) {
      if (byId.has(grant.parent_id)) result = getDepth(grant.parent_id) + 1
      else if (!knownGrantIds.has(grant.parent_id)) warnings.push(`Parent ${shortId(grant.parent_id)} is outside this bounded snapshot.`)
    }
    if (invalidCycleNodes.has(id)) result = 0
    stack.pop(); visiting.delete(id); depth.set(id, result); return result
  }
  for (const grant of grants) getDepth(grant.grant_id)
  const levels = new Map<number, Grant[]>()
  for (const grant of grants) { const d = depth.get(grant.grant_id) ?? 0; levels.set(d, [...(levels.get(d) ?? []), grant]) }
  const rows = new Map<string, number>()
  let row = 0
  for (const group of [...levels.entries()].sort((a, b) => a[0] - b[0])) {
    for (const grant of group[1]) { rows.set(grant.grant_id, row++); }
  }
  const descendants = selectedId ? descendantsOf(lineageGrants, selectedId) : new Set<string>()
  const nodes: Node[] = grants.map(grant => ({ id: grant.grant_id, type: 'grant', position: { x: (depth.get(grant.grant_id) ?? 0) * 330, y: (rows.get(grant.grant_id) ?? 0) * 136 }, data: { grant, parentMissing: Boolean(grant.parent_id && !knownGrantIds.has(grant.parent_id)), highlighted: grant.grant_id === selectedId || descendants.has(grant.grant_id) } }))
  const edges: Edge[] = grants.filter(grant => grant.parent_id && byId.has(grant.parent_id) && !invalidCycleNodes.has(grant.grant_id) && !invalidCycleNodes.has(grant.parent_id) && (depth.get(grant.grant_id) ?? 0) > (depth.get(grant.parent_id) ?? 0)).map(grant => ({ id: `${grant.parent_id}-${grant.grant_id}`, source: grant.parent_id!, target: grant.grant_id, animated: Boolean(selectedId && (grant.grant_id === selectedId || descendants.has(grant.grant_id))), style: { stroke: selectedId && (grant.grant_id === selectedId || descendants.has(grant.grant_id)) ? '#78ddb1' : '#42514a', strokeWidth: 1.5 }, type: 'smoothstep' }))
  return { nodes, edges, warnings: [...new Set(warnings)] }
}

function AuthorityPage({ data, open, Flow }: { data: Snapshot; open: (selection: PanelSelection) => void; Flow: FlowLibrary }) {
  const [filter, setFilter] = useState('ALL'); const [selected, setSelected] = useState<string | null>(null)
  const [search, setSearch] = useState(''); const [scopeFilter, setScopeFilter] = useState('ALL')
  const [compact, setCompact] = useState(() => window.innerWidth <= 760)
  useEffect(() => {
    const update = () => setCompact(window.innerWidth <= 760)
    window.addEventListener('resize', update)
    return () => window.removeEventListener('resize', update)
  }, [])
  const grants = useMemo(() => data.grants.filter(g => (filter === 'ALL' || g.display_state === filter)
    && (scopeFilter === 'ALL' || g.scopes.includes(scopeFilter))
    && (!search || `${g.grant_id} ${g.subject_principal} ${g.scopes.join(' ')}`.toLowerCase().includes(search.toLowerCase()))), [data.grants, filter, scopeFilter, search])
  const knownGrantIds = useMemo(() => new Set(data.grants.map(grant => grant.grant_id)), [data.grants])
  const graph = useMemo(() => layoutGraph(grants, data.grants, selected, knownGrantIds), [grants, data.grants, selected, knownGrantIds])
  const graphWarnings = data.bounds?.grants?.complete === false
    ? [...graph.warnings, `Showing ${data.bounds.grants.included} of ${data.bounds.grants.total} grants; lineage is partial.`]
    : graph.warnings
  const selectedGrant = data.grants.find(g => g.grant_id === selected)
  const grantNodeTypes = useMemo<NodeTypes>(() => ({ grant: makeGrantNode(Flow) }), [Flow])
  const ReactFlowView = Flow.ReactFlow
  return <><SectionTitle eyebrow="Workspace / Authority" title="Authority explorer" description="Grant lineage comes from parent relationships stored by the Broker. Independent roots remain separate." right={<span className="subtle-count">{grants.length} of {data.grants.length} grants</span>} />
    <div className="toolbar graph-toolbar"><label className="search-field"><Search size={15}/><input aria-label="Search grants" placeholder="Search ID, principal, or scope…" value={search} onChange={e => setSearch(e.target.value)} /></label><div className="filter-row"><select aria-label="Filter grant status" value={filter} onChange={e => setFilter(e.target.value)}>{['ALL', 'ACTIVE', 'REVOKED', 'EXPIRED'].map(value => <option key={value} value={value}>{humanize(value)}</option>)}</select><select aria-label="Filter grant scope" value={scopeFilter} onChange={e => setScopeFilter(e.target.value)}><option value="ALL">All scopes</option>{[...new Set(data.grants.flatMap(g => g.scopes))].sort().map(scope => <option key={scope}>{scope}</option>)}</select></div><div className="graph-key"><span><i className="active-key" />Active</span><span><i className="revoked-key" />Revoked</span><span><i className="lineage-key" />Selected descendants</span></div></div>
    <section className="panel graph-panel"><div className="graph-canvas" aria-label="Grant authority graph">{grants.length ? <ReactFlowView key={compact ? 'compact' : 'wide'} nodes={graph.nodes} edges={graph.edges} nodeTypes={grantNodeTypes} defaultViewport={compact ? { x: 12, y: 12, zoom: 0.38 } : { x: 28, y: 28, zoom: 0.72 }} fitView fitViewOptions={{ padding: 0.25, maxZoom: 0.85 }} onNodeClick={(_, node) => { setSelected(node.id); open({ kind: 'grant', id: node.id }) }} onPaneClick={() => setSelected(null)} minZoom={0.15} maxZoom={1.6} nodesDraggable={false} nodesConnectable={false} elementsSelectable proOptions={{ hideAttribution: true }}><Flow.Controls showFitView /></ReactFlowView> : <EmptyState icon={Network} title="No matching grant" text="Change the search or filters to explore this bounded Broker snapshot." />}</div>
      <div className="graph-footer"><span><span className="pulse-dot" />Broker grant snapshot</span><span>Pan to explore · scroll to zoom · select a node for details</span>{graphWarnings.length > 0 && <span className="warning-text"><AlertCircle size={13} />{graphWarnings.length} relationship warning{graphWarnings.length > 1 ? 's' : ''}</span>}</div>
    </section>{graphWarnings.length > 0 && <div className="inline-warning">{graphWarnings.slice(0, 3).map(w => <p key={w}><AlertCircle size={14} />{w}</p>)}</div>}
    {selectedGrant && <div className="selection-strip"><div><span className="eyebrow">Selected grant · {selectedGrant.parent_id ? 'Delegated' : 'Independent root'}</span><strong title={selectedGrant.grant_id}>{shortId(selectedGrant.grant_id, 14)}</strong></div><span>{descendantsOf(data.grants, selectedGrant.grant_id).size} descendants in current snapshot{data.bounds?.grants?.complete === false ? ' · partial' : ''}</span><Button size="sm" onClick={() => open({ kind: 'grant', id: selectedGrant.grant_id })}>Inspect details <ChevronRight size={14} /></Button><button className="icon-button" aria-label="Clear grant selection" onClick={() => setSelected(null)}><X size={15} /></button></div>}
  </>
}

function OperationsPage({ data, open }: { data: Snapshot; open: (selection: PanelSelection) => void }) {
  const [sorting, setSorting] = useState<SortingState>([{ id: 'admitted_seq', desc: true }]); const [globalFilter, setGlobalFilter] = useState('')
  const [stateFilter, setStateFilter] = useState('ALL')
  const columns = useMemo<ColumnDef<Operation>[]>(() => [
    { accessorKey: 'operation_id', header: 'OPERATION', cell: info => <span className="mono-cell">{shortId(String(info.getValue()), 11)}</span> },
    { accessorKey: 'tool_id', header: 'ROUTE', cell: info => <span className="route-cell"><Terminal size={14} />{String(info.getValue())}</span> },
    { accessorKey: 'grant_id', header: 'GRANT', cell: info => <span className="mono-cell">{shortId(String(info.getValue()), 9)}</span> },
    { accessorKey: 'state', header: 'STATE', cell: info => <StatusBadge state={String(info.getValue())} /> },
    { accessorFn: row => data.events.find(event => event.seq === row.admitted_seq)?.created_at ?? null, id: 'occurred_at', header: 'TIME', cell: info => <span className="quiet">{dateTime(info.getValue<number | null>())}</span> },
  ], [data.events])
  const filteredOperations = useMemo(() => data.operations.filter(operation => stateFilter === 'ALL' || operation.state === stateFilter), [data.operations, stateFilter])
  // oxlint-disable-next-line react/incompatible-library -- table methods are consumed only by this render, not memoized downstream.
  const table = useReactTable({ data: filteredOperations, columns, state: { sorting, globalFilter }, onSortingChange: setSorting, onGlobalFilterChange: setGlobalFilter, getCoreRowModel: getCoreRowModel(), getSortedRowModel: getSortedRowModel(), getFilteredRowModel: getFilteredRowModel() })
  return <><SectionTitle eyebrow="Operate / Execution" title="Operations" description="Broker admission records, bounded to the latest 100. Protected payloads are never included." right={<span className="subtle-count">{table.getFilteredRowModel().rows.length} operations</span>} />
    <div className="toolbar"><label className="search-field"><Search size={16} /><input aria-label="Search operations" placeholder="Filter by operation, grant, or route…" value={globalFilter} onChange={e => setGlobalFilter(e.target.value)} /></label><label className="select-filter"><ListFilter size={15} /><span className="sr-only">Operation state</span><select aria-label="Filter operations by state" value={stateFilter} onChange={e => setStateFilter(e.target.value)}><option value="ALL">All states</option>{[...new Set(data.operations.map(operation => operation.state))].sort().map(state => <option value={state} key={state}>{humanize(state)}</option>)}</select></label></div>
    <section className="panel table-panel"><div className="data-table operations-table"><table><thead><tr>{table.getHeaderGroups().map(group => group.headers.map(header => <th key={header.id}><button onClick={header.column.getToggleSortingHandler()}>{flexRender(header.column.columnDef.header, header.getContext())}<span className="sort-indicator">{header.column.getIsSorted() === 'asc' ? '↑' : header.column.getIsSorted() === 'desc' ? '↓' : '↕'}</span></button></th>))}</tr></thead><tbody>{table.getRowModel().rows.map(row => <tr key={row.id} tabIndex={0} onClick={() => open({ kind: 'operation', id: row.original.operation_id })} onKeyDown={e => e.key === 'Enter' && open({ kind: 'operation', id: row.original.operation_id })}>{row.getVisibleCells().map(cell => <td key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</td>)}</tr>)}</tbody></table>{!table.getRowModel().rows.length && <EmptyState icon={Workflow} title="No matching operations" text="Try another search term or clear the filter." />}</div></section>
    <div className="evidence-note"><Database size={15} /><span>Execution evidence is derived from Broker sequence numbers and events. An admission record is not proof that a remote effect completed.</span></div>
  </>
}

function RevocationsPage({ data, open, mode, refresh, onControlSession }: { data: Snapshot; open: (selection: PanelSelection) => void; mode: Mode; refresh: () => void; onControlSession: (active: boolean) => void }) {
  const [controlsAvailable, setControlsAvailable] = useState(false)
  const [controlCode, setControlCode] = useState('')
  const [csrf, setCsrf] = useState('')
  const [controlExpiresAt, setControlExpiresAt] = useState(0)
  const [target, setTarget] = useState('')
  const [preview, setPreview] = useState<{ grantId: string; seq: number; at: number } | null>(null)
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- leaving live mode must synchronously discard operator-only capabilities.
    if (mode !== 'live') { setControlsAvailable(false); setCsrf(''); onControlSession(false); return }
    fetch('/api/capabilities', { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(3000) })
      .then(response => response.ok ? response.json() : null)
      .then(value => setControlsAvailable(Boolean(value?.revocation_controls)))
      .catch(() => setControlsAvailable(false))
  }, [mode, onControlSession])
  useEffect(() => {
    if (mode !== 'live') return
    fetch('/api/control-session', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: '{}', cache: 'no-store', signal: AbortSignal.timeout(3000) })
      .then(response => response.ok ? response.json() : null)
      .then(value => { if (value?.csrf_token) { setCsrf(value.csrf_token); setControlExpiresAt(Date.now() + Number(value.expires_in ?? 0) * 1000); onControlSession(true) } })
      .catch(() => undefined)
  }, [mode, onControlSession])
  useEffect(() => {
    if (!csrf || !controlExpiresAt) return
    const timer = window.setTimeout(() => { setCsrf(''); onControlSession(false); setMessage('Mutation session expired. Unlock it again with the one-time control code after restarting the console.') }, Math.max(0, controlExpiresAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [csrf, controlExpiresAt, onControlSession])
  const descendants = target ? descendantsOf(data.grants, target) : new Set<string>()
  const affectedIds = new Set([...(target ? [target] : []), ...descendants])
  const affectedGrants = data.grants.filter(grant => affectedIds.has(grant.grant_id))
  const unaffectedGrants = data.grants.filter(grant => grant.display_state === 'ACTIVE' && !affectedIds.has(grant.grant_id))
  const affectedJobs = (data.queue_jobs ?? []).filter(job => affectedIds.has(job.grant_id))
  const affectedDispatches = data.dispatches.filter(dispatch => affectedIds.has(dispatch.grant_id))
  const bounded = data.bounds?.grants?.complete !== false && data.bounds?.queue_jobs?.complete !== false
    && data.bounds?.dispatches?.complete !== false
  async function unlockControl() {
    setMessage('')
    try {
      const response = await fetch('/session', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: controlCode, mode: 'control' }), signal: AbortSignal.timeout(4000) })
      if (!response.ok) throw new Error(response.status === 401 ? 'Control code is invalid, expired, or already used.' : `Could not open mutation session (${response.status}).`)
      const value = await response.json() as { csrf_token: string; expires_in: number }
      setCsrf(value.csrf_token); setControlExpiresAt(Date.now() + value.expires_in * 1000); onControlSession(true); setControlCode(''); setMessage('Separate, short-lived mutation session unlocked. Read-only session remains separate.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Mutation session could not be opened.') }
  }
  async function revoke() {
    if (!preview || preview.grantId !== target || !csrf || busy) return
    setBusy(true); setMessage('')
    try {
      const response = await fetch('/api/revocations', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify({ grant_id: target, reason: 'dashboard_operator_request', expected_snapshot_seq: preview.seq }), signal: AbortSignal.timeout(6500) })
      const payload = await response.json().catch(() => ({})) as { outcome?: string; error?: string | { code?: string; message?: string } }
      const errorObject = typeof payload.error === 'object' ? payload.error : null
      if (response.status === 409 && errorObject?.code === 'STALE_SNAPSHOT') {
        setMessage('Broker state changed after this preview. No new revocation was accepted. Refresh and review the impact again.')
        setPreview(null); refresh(); return
      }
      if (!response.ok) {
        if (response.status === 401 || response.status === 403) { setCsrf(''); onControlSession(false) }
        throw new Error(errorObject?.message ?? (typeof payload.error === 'string' ? payload.error : `Broker rejected revocation (${response.status}).`))
      }
      setMessage(`Broker confirmed the authority cutoff. Closure receipt: ${payload.outcome ?? 'refresh to inspect'}. This does not establish external work closure.`)
      setPreview(null); refresh()
    } catch (error) {
      setMessage(error instanceof Error ? `${error.message} Refresh the Broker snapshot before retrying.` : 'Request outcome is uncertain. Refresh before taking another action.')
    } finally { setBusy(false) }
  }
  const receiptsByRev = new Map(latestReceipts(data.receipts).map(r => [r.revocation_id, r]))
  const revocations = [...data.revocations].sort((a, b) => b.requested_at - a.requested_at)
  const activeTargets = data.grants.filter(grant => grant.display_state === 'ACTIVE')
  const targetRecord = target ? data.grants.find(grant => grant.grant_id === target) : undefined
  const targetActive = targetRecord?.display_state === 'ACTIVE'
  const grantChoices = targetRecord && !targetActive ? [...activeTargets, targetRecord] : activeTargets
  return <><SectionTitle eyebrow="Operate / Authority cutoff" title="Revocations" description="Committed cutoffs prevent new reservations in the revoked lineage. They do not prove an accepted external operation stopped." right={<span className="read-only-pill"><LockKeyhole size={13} /> {csrf ? 'Mutation unlocked' : 'Read only'}</span>} />
    <div className="callout warn-callout"><ShieldAlert size={17} /><div><strong>Revocation is not external cancellation</strong><p>Previously reserved or dispatched work may still complete. Review the linked receipt and independent evidence before interpreting closure.</p></div></div>
    <section className="panel impact-panel"><div className="panel-heading"><div><h2>Revocation impact preview</h2><p>Read-only Broker snapshot · sequence #{data.snapshot_seq ?? 'unavailable'} · observed {dateTime(data.observed_at)}</p></div>{controlsAvailable && mode === 'live' && <span className="subtle-count">Operator controls enabled at launch</span>}</div>
      {mode === 'demo' ? <div className="inline-warning"><p><Activity size={14}/>Demo Mode is synthetic and cannot revoke live authority.</p></div> : null}
      {mode === 'live' && !bounded && <div className="inline-warning"><p><AlertCircle size={14}/>Snapshot is truncated or missing completeness metadata. Full impact cannot be determined; revoke action remains unavailable.</p></div>}
      <div className="impact-select"><label htmlFor="impact-grant">Grant to inspect</label><select id="impact-grant" value={target} onChange={event => { setTarget(event.target.value); setPreview(null); setMessage('') }}><option value="">Select a grant…</option>{grantChoices.map(grant => <option key={grant.grant_id} value={grant.grant_id}>{grant.display_state !== 'ACTIVE' ? `${grant.display_state} · ` : ''}{shortId(grant.grant_id, 13)} · {shortId(grant.subject_principal, 10)} · {grant.parent_id ? 'delegated' : 'independent root'}</option>)}</select></div>
      {target && <><div className="impact-metrics"><div><small>Selected · {targetRecord?.display_state ?? 'not in snapshot'}</small><strong title={target}>{shortId(target, 14)}</strong></div><div><small>Affected lineage</small><strong>{affectedGrants.length} grants</strong></div><div><small>Unaffected active grants</small><strong>{unaffectedGrants.length}</strong></div><div><small>Queued / dispatched</small><strong>{affectedJobs.length} jobs · {affectedDispatches.length} reservations</strong></div></div>
        <div className="impact-columns"><div><h3>Affected descendants</h3>{affectedGrants.filter(grant => grant.grant_id !== target).map(grant => <p key={grant.grant_id}><ShieldAlert size={13}/><span title={grant.grant_id}>{shortId(grant.grant_id, 12)}</span> · {shortId(grant.subject_principal, 10)}</p>)}{!descendants.size && <small>No descendants recorded.</small>}</div><div><h3>Independent active grants</h3>{unaffectedGrants.slice(0, 12).map(grant => <p key={grant.grant_id}><BadgeCheck size={13}/><span title={grant.grant_id}>{shortId(grant.grant_id, 12)}</span> · {shortId(grant.subject_principal, 10)}</p>)}{unaffectedGrants.length > 12 && <small>{unaffectedGrants.length - 12} more in snapshot</small>}{!unaffectedGrants.length && <small>None in this snapshot.</small>}</div></div>
        <div className="impact-obligations"><h3>Existing work and external uncertainty</h3>{affectedJobs.length ? affectedJobs.map(job => <p key={job.job_id}><CircleHelp size={14}/>{job.state} · {shortId(job.job_id, 11)}{job.dispatch_id ? ` · dispatch ${shortId(job.dispatch_id, 10)}` : ''}</p>) : <p>No active queue jobs are present in this snapshot.</p>}{affectedDispatches.filter(item => ['IN_FLIGHT','DISPATCH_RESERVED','AMBIGUOUS'].includes(item.state)).map(item => <p key={item.dispatch_id}><AlertCircle size={14}/>{item.state} · {shortId(item.dispatch_id, 11)} · external outcome UNKNOWN unless independent terminal evidence exists</p>)}<small>Cancellation requests, timeouts, and process exits are not proof that an external effect stopped.</small></div>
        <div className="impact-actions">{!csrf ? controlsAvailable && <><input aria-label="One-time mutation control code" type="password" autoComplete="off" placeholder="One-time control code" value={controlCode} onChange={event => setControlCode(event.target.value)} /><Button size="sm" disabled={!controlCode} onClick={unlockControl}><LockKeyhole size={14}/>Unlock separate control session</Button></> : <><Button size="sm" variant="secondary" onClick={() => { setPreview({ grantId: target, seq: data.snapshot_seq ?? -1, at: Date.now()/1000 }); setMessage('Preview captured. Broker will reject the action if its event sequence changes before revocation.') }} disabled={!bounded || !targetActive || data.snapshot_seq == null}>Capture impact snapshot</Button>{preview?.grantId === target && <Button size="sm" variant="danger" disabled={!bounded || !targetActive || data.snapshot_seq !== preview.seq || busy || preview.seq < 0} onClick={revoke}>{busy ? 'Submitting…' : 'Revoke selected grant'}</Button>}</>}</div>
      </>}{message && <p className="impact-message" role="status">{message}</p>}{controlsAvailable && !csrf && mode === 'live' && <small>Dashboard mutation is opt-in at console startup. The control code is printed separately and expires with the console process.</small>}{!controlsAvailable && mode === 'live' && <small>Console is read-only. To enable the separately authenticated mode, restart with <code>--enable-revocation-controls</code>.</small>}
    </section>
    <section className="panel table-panel"><div className="panel-heading"><div><h2>Recorded revocations</h2><p>Source: authenticated Broker revocation ledger</p></div><span className="subtle-count">{revocations.length} entries</span></div>
      {revocations.map(rev => { const receipt = receiptsByRev.get(rev.revocation_id); const grant = data.grants.find(g => g.grant_id === rev.grant_id); return <button className="revocation-row" key={rev.revocation_id} onClick={() => open({ kind: 'revocation', id: rev.revocation_id })}><span className="revocation-marker"><ShieldAlert size={16} /></span><span className="revocation-main"><strong>{shortId(rev.grant_id, 12)}</strong><small>{shortId(rev.subject_principal, 10)}{grant?.parent_id ? ` · delegated from ${shortId(grant.parent_id)}` : ' · root grant'}</small></span><span className="revocation-cutoff"><small>Cutoff sequence</small><strong>#{rev.cutoff_seq} · epoch {rev.target_epoch}</strong></span><span className="revocation-time"><small>{dateTime(rev.requested_at)}</small><StatusBadge state={receipt?.outcome ?? 'UNKNOWN'} /></span><ChevronRight size={16} className="row-chevron" /></button> })}
      {!revocations.length && <EmptyState icon={ShieldCheck} title="No revocations recorded" text="Broker revocation events will appear here when they occur." />}
    </section><p className="footnote"><Database size={14} /> Revocation mutates only through the existing Broker operator API. A successful authority cutoff is separate from external Effect Closure.</p>
  </>
}

function IncidentReplay({ data, open }: { data: Snapshot; open: (selection: PanelSelection) => void }) {
  const sequence = [...data.events].sort((a, b) => a.seq - b.seq)
  const gaps: string[] = []
  for (let index = 1; index < sequence.length; index++) if (sequence[index].seq > sequence[index - 1].seq + 1) gaps.push(`${sequence[index - 1].seq + 1}–${sequence[index].seq - 1}`)
  function selectEvent(event: Snapshot['events'][number]) {
    const revocation = data.revocations.find(item => item.grant_id === event.subject_id || item.revocation_id === event.subject_id)
    const operation = data.operations.find(item => item.operation_id === event.subject_id)
    const receipt = data.receipts.find(item => item.receipt_id === event.subject_id || item.revocation_id === event.subject_id)
    if (revocation) open({ kind: 'revocation', id: revocation.revocation_id })
    else if (operation) open({ kind: 'operation', id: operation.operation_id })
    else if (receipt) open({ kind: 'receipt', id: receipt.receipt_id })
    else { const grant = data.grants.find(item => item.grant_id === event.subject_id); if (grant) open({ kind: 'grant', id: grant.grant_id }) }
  }
  return <><SectionTitle eyebrow="Operate / Timeline" title="Incident replay" description="Replay uses recorded Broker sequence order. Timestamps are shown as observations and do not define causal order." right={<span className="subtle-count">{sequence.length} retained events</span>} />
    {data.bounds?.events?.complete === false && <div className="inline-warning"><p><AlertCircle size={14}/>Event history is truncated: displaying {data.bounds.events.included} of {data.bounds.events.total} retained rows. This is not a complete incident record.</p></div>}
    {gaps.length > 0 && <div className="inline-warning"><p><CircleHelp size={14}/>Sequence gaps inside the retained window: {gaps.slice(0, 6).join(', ')}{gaps.length > 6 ? ` and ${gaps.length - 6} more` : ''}. Missing events are not reconstructed.</p></div>}
    {sequence.length ? <section className="panel replay-panel"><div className="replay-axis" aria-label="Sequence-ordered incident events">{sequence.map(event => <button className="replay-event" key={event.seq} aria-label={`${humanize(event.kind)} sequence ${event.seq}, subject ${event.subject_id}`} onClick={() => selectEvent(event)}><span className={`replay-dot ${event.kind.includes('REVOK') ? 'warning' : event.kind.includes('EFFECT') ? 'effect' : ''}`}/><span className="replay-body"><span><strong>{humanize(event.kind)}</strong><small>Subject <code title={event.subject_id}>{shortId(event.subject_id, 13)}</code></small></span><span className="replay-meta"><strong>Sequence #{event.seq}</strong><time>{dateTime(event.created_at)}</time></span></span></button>)}</div><p className="footnote">Sequence numbers order Broker ledger records. Wall-clock values can drift and are not proof of external-effect ordering.</p></section> : <section className="panel"><EmptyState icon={Activity} title="No retained events" text="No Broker event records are present in this snapshot." /></section>}
  </>
}

function ReceiptsPage({ data, open }: { data: Snapshot; open: (selection: PanelSelection) => void }) {
  const latestByRevocation = latestReceipts(data.receipts)
  const currentEnforcement = data.cooperative_closure?.current_enforcement ?? []
  return <><SectionTitle eyebrow="Operate / Evidence" title="Receipts & evidence" description="Closure outcomes reflect available evidence at the recorded revision. Unknown is never treated as success." right={<span className="subtle-count">{data.receipts.length} latest receipts</span>} />
    <section className="panel"><div className="panel-heading"><div><span className="panel-eyebrow">Live challenge observations</span><h2>Current cooperative enforcement</h2></div><span className="subtle-count">Point-in-time · max age {data.cooperative_closure?.current_verification_max_age_seconds ?? 60}s</span></div>
      {currentEnforcement.length ? <div className="obligation-list">{currentEnforcement.map(item => <div key={`${item.sink_id}:${item.grant_id}`}><span>{item.sink_id} · grant {shortId(item.grant_id, 12)} · generation {item.fence_generation ?? '—'}</span><strong><StatusBadge state={item.state} /> {humanize(item.detail_code)} · {dateTime(item.checked_at)}</strong></div>)}</div> : <p className="scope-note">No authenticated current-state challenge has been recorded. Historical CLOSED receipts describe their recorded evidence and do not establish present sink state.</p>}
      <p className="footnote">A VERIFIED result is a fresh, signed snapshot for the registered cooperative reference sink. It is not continuous proof and does not cover generic MCP, direct execution, or privileged storage rollback.</p>
    </section>
    {latestByRevocation.length ? <div className="receipt-grid">{latestByRevocation.map(receipt => <button className={`receipt-card ${receipt.outcome.toLowerCase()}`} key={receipt.receipt_id} onClick={() => open({ kind: 'receipt', id: receipt.receipt_id })}><div className="receipt-card-top"><span className={`receipt-emblem ${receipt.outcome.toLowerCase()}`}>{receipt.outcome === 'CLOSED' ? <BadgeCheck size={20} /> : receipt.outcome === 'PARTIAL' ? <AlertCircle size={20} /> : <CircleHelp size={20} />}</span><StatusBadge state={receipt.outcome} /></div><strong className="receipt-scope">{shortId(receipt.scope?.grant_id ?? receipt.revocation_id, 12)}</strong><p>{receipt.outcome === 'UNKNOWN' ? 'External outcome cannot be established from available evidence.' : receipt.outcome === 'PARTIAL' ? 'One or more closure obligations remain unresolved.' : receipt.external_closure === 'SCOPED_VERIFIED' ? 'Scoped closure verified for the registered cooperative sink.' : 'Receipt satisfied its declared local evidence predicate.'}</p><div className="receipt-card-meta"><span>Revision {receipt.revision}</span><span>Sequence #{receipt.created_seq}</span><ChevronRight size={15} /></div></button>)}</div> : <section className="panel"><EmptyState icon={FileCheck2} title="No receipts yet" text="A receipt is created when a revocation is evaluated. This page does not infer closure from missing events." /></section>}
    <div className="callout neutral-callout"><CircleHelp size={17} /><div><strong>What `UNKNOWN` means</strong><p>The Broker cannot verify a terminal external outcome. Cancellation acknowledgements, process exits, timeouts, and ordinary MCP responses are not closure evidence.</p></div></div>
  </>
}

function IntegrationsPage({ data }: { data: Snapshot }) {
  const routes = data.tools
  const [profile, setProfile] = useState('generic-mcp')
  const profiles = [
    { id: 'generic-mcp', name: 'Generic MCP stdio', version: 'MCP Python SDK 2.2.0', install: 'uv sync --locked --extra mcp', status: 'VERIFIED_SCOPED', detail: 'Official SDK Client → stdio proxy → Broker → fixture upstream. Tool-call control tested; upstream late effect may remain unknown.' },
    { id: 'codex', name: 'Codex', version: 'Codex CLI fixture 0.175.0', install: 'uv sync --locked --extra connect --extra mcp', status: 'NOT_TESTED', detail: 'Isolated configuration registration only. Actual Codex Tool Call is NOT_RUN.' },
    { id: 'claude', name: 'Claude Code', version: 'No runtime version verified', install: 'uv sync --locked --extra connect --extra mcp', status: 'NOT_TESTED', detail: 'Configuration fixture only; client runtime not invoked.' },
    { id: 'cursor', name: 'Cursor', version: 'No runtime version verified', install: 'uv sync --locked --extra connect --extra mcp', status: 'NOT_TESTED', detail: 'Configuration fixture only; client runtime not invoked.' },
    { id: 'langchain', name: 'LangChain', version: '1.6.0', install: 'uv sync --locked --extra langchain', status: 'VERIFIED_SCOPED', detail: 'Selected create_agent middleware paths tested. Not every tool or hosted path is mediated.' },
    { id: 'langgraph', name: 'LangGraph', version: '1.3.2', install: 'uv sync --locked --extra langgraph', status: 'VERIFIED_SCOPED', detail: 'Selected StateGraph, ToolNode, checkpoint and replay paths tested. Arbitrary checkpoint backends not certified.' },
    { id: 'agents', name: 'OpenAI Agents SDK', version: '0.27.0', install: 'uv sync --locked --extra agents', status: 'VERIFIED_SCOPED', detail: 'Offline Runner/FunctionTool path with deterministic ScriptedModel tested. Hosted tools and handoffs excluded.' },
  ]
  const selectedProfile = profiles.find(item => item.id === profile)!
  return <><SectionTitle eyebrow="System / Runtime routes" title="Integrations" description="Configured tool routes are read from the Broker registry. Client launch telemetry is not currently stored." right={<span className="subtle-count">{routes.length} registered routes</span>} />
    <div className="callout neutral-callout"><Globe2 size={17} /><div><strong>Configured routes do not equal verified agent clients</strong><p>Route registration shows what the Broker is configured to protect. It does not prove Codex, Claude Code, or Cursor invoked the route.</p></div></div>
    <div className="integration-grid">{routes.map(route => <RouteCard key={route.tool_id} route={route} />)}</div>
    <section className="panel wizard-panel"><div className="panel-heading"><div><h2>Integration guide</h2><p>Configuration preview and Doctor steps only. Selecting a profile never edits a client configuration.</p></div><span className="read-only-pill"><LockKeyhole size={13}/> Fixture safe</span></div><div className="wizard-layout"><nav className="wizard-profiles" aria-label="Integration profiles">{profiles.map(item => <button key={item.id} className={profile === item.id ? 'selected' : ''} onClick={() => setProfile(item.id)}><span>{item.name}</span><StatusBadge state={item.status}/></button>)}</nav><div className="wizard-detail"><div className="wizard-detail-head"><div><span className="eyebrow">{selectedProfile.version}</span><h3>{selectedProfile.name}</h3></div><StatusBadge state={selectedProfile.status}/></div><p>{selectedProfile.detail}</p><ol><li><strong>Install in the repository environment</strong><code>{selectedProfile.install}</code></li><li><strong>Register trusted tool routes</strong><span>Use the existing Broker registry and reviewed upstream configuration.</span></li><li><strong>Preview connection</strong><code>uv run --locked grantfence doctor --json</code></li><li><strong>Run a safe fixture</strong><code>uv run --locked grantfence doctor --test --json</code></li></ol><div className="wizard-notice"><CircleHelp size={15}/><span>Real client settings are never read or changed by this guide. Client-specific status above is based on the repository compatibility matrix.</span></div></div></div></section>
    <section className="panel client-matrix"><div className="panel-heading"><div><h2>Client verification</h2><p>Actual client Tool Call status, separate from configured routes</p></div></div>{[['Codex CLI', 'Isolated configuration fixture only · real tool call NOT_RUN', 'NOT_TESTED'], ['Claude Code', 'Fixture configuration only · runtime not invoked', 'NOT_TESTED'], ['Cursor', 'Fixture configuration only · runtime not invoked', 'NOT_TESTED'], ['Framework adapters', 'Selected local runtime paths only', 'VERIFIED_SCOPED']].map(([name, detail, state]) => <div className="client-row" key={name}><span><span className="client-mark"><Command size={16} /></span><strong>{name}</strong></span><span>{detail}</span><StatusBadge state={state} /></div>)}</section>
    <section className="panel coverage-panel"><div className="panel-heading"><div><h2>Security coverage map</h2><p>Observed Broker runtime facts and tested boundaries are labeled separately.</p></div></div><div className="coverage-split"><div><h3>Live Broker snapshot</h3>{[["Registered routes", `${routes.length} configured`, "CONFIGURED"], ["Grant registry", `${data.grants.length} included`, data.bounds?.grants?.complete === false ? "UNKNOWN" : "VERIFIED_SCOPED"], ["Database", `Schema ${data.runtime.database_schema_version} · ${data.runtime.database_journal_mode}`, "CONFIGURED"], ["Open external obligations", `${data.queue_obligations.reduce((sum, row) => sum + row.count, 0)} unresolved queue records`, data.queue_obligations.length ? "UNKNOWN" : "VERIFIED_SCOPED"]].map(([name, detail, status]) => <div className="coverage-row" key={name}><span><strong>{name}</strong><small>{detail}</small></span><StatusBadge state={status}/></div>)}</div><div><h3>Static compatibility boundary</h3>{[["New reservations after revoke", "Broker route checks", "VERIFIED_SCOPED"], ["MCP client profile", "Official SDK stdio profile", "VERIFIED_SCOPED"], ["Codex / Claude / Cursor actual tool calls", "Not observed in this environment", "NOT_TESTED"], ["Direct shell / arbitrary network", "Outside registered Broker routes", "OUTSIDE_BOUNDARY"], ["External operation terminal fencing", "Requires upstream evidence contract", "UNKNOWN"]].map(([name, detail, status]) => <div className="coverage-row" key={name}><span><strong>{name}</strong><small>{detail}</small></span><StatusBadge state={status}/></div>)}</div></div></section>
  </>
}
function RouteCard({ route }: { route: ToolRoute }) {
  return <article className="panel route-card"><div className="route-card-top"><span className="route-symbol"><Terminal size={17} /></span><StatusBadge state="ACTIVE" /></div><strong>{route.tool_id}</strong><p>{route.effect_class} effect · {humanize(route.route_kind)} route</p><div className="route-card-meta"><span>Revision {route.route_revision}</span><span>Schema <code>{route.schema_hash.slice(0, 8)}</code></span></div></article>
}

function SettingsPage({ data, mode, refreshSeconds, setRefreshSeconds, theme, setTheme }: { data: Snapshot; mode: Mode; refreshSeconds: number; setRefreshSeconds: (value: number) => void; theme: 'dark' | 'light'; setTheme: (value: 'dark' | 'light') => void }) {
  const items = [
    ['Broker connection', 'Authenticated loopback snapshot', 'PASS'],
    ['Database schema', `Schema ${data.runtime.database_schema_version}`, 'PASS'],
    ['Storage mode', data.runtime.database_journal_mode.toUpperCase(), 'PASS'],
    ['Operator browser session', 'Short-lived HttpOnly cookie', 'ACTIVE'],
    ['External closure evidence', 'Requires cooperating sink fencing', 'UNKNOWN'],
    ['Host isolation', 'Same-UID local boundary', 'UNSUPPORTED'],
    ['Direct shell / network paths', 'Outside Broker control', 'NOT TESTED'],
  ]
  return <><SectionTitle eyebrow="System / Diagnostics" title="Settings & diagnostics" description="Runtime facts and security boundary. The console does not expose credentials or private configuration." right={<span className="read-only-pill"><LockKeyhole size={13} /> Read only</span>} />
    <section className="panel runtime-card"><div className="panel-heading"><div><h2>Runtime</h2><p>Source: {data.source}</p></div><span className="version-pill">v{data.runtime.grantfence_version}</span></div><div className="runtime-facts"><div><small>Broker transport</small><strong>{data.runtime.transport}</strong></div><div><small>Last snapshot</small><strong>{dateTime(data.observed_at)}</strong></div><div><small>Database schema</small><strong>{data.runtime.database_schema_version}</strong></div><div><small>Mode</small><strong>{mode === 'demo' ? 'Synthetic Demo Mode' : 'Live Broker'}</strong></div></div><div className="preferences-row"><label>Automatic refresh<select aria-label="Automatic refresh interval" value={refreshSeconds} onChange={e => setRefreshSeconds(Number(e.target.value))}><option value={5}>Every 5 seconds</option><option value={15}>Every 15 seconds</option><option value={30}>Every 30 seconds</option><option value={60}>Every 60 seconds</option><option value={0}>Off</option></select></label><label>Appearance<select aria-label="Color theme" value={theme} onChange={e => setTheme(e.target.value as 'dark' | 'light')}><option value="dark">Dark</option><option value="light">Light</option></select></label></div></section>
    <section className="panel diagnostics-panel"><div className="panel-heading"><div><h2>Security diagnostics</h2><p>Observed runtime checks and declared boundaries</p></div><span className="subtle-count">{items.length} checks</span></div>{items.map(([label, detail, status]) => <div className="diagnostic-row" key={label}><span className="diagnostic-icon">{status === 'PASS' || status === 'ACTIVE' ? <BadgeCheck size={16} /> : status === 'UNKNOWN' ? <CircleHelp size={16} /> : <AlertCircle size={16} />}</span><span><strong>{label}</strong><small>{detail}</small></span><StatusBadge state={status} /></div>)}</section>
    <div className="callout warn-callout"><Shield size={17} /><div><strong>Local control boundary</strong><p>GrantFence mediates only explicitly registered routes through the Broker. Direct shell, Python, unregistered network paths, same-UID processes, and non-cooperating upstream behavior are not isolated by this console.</p></div></div>
  </>
}

function Drawer({ selection, data, onClose }: { selection: PanelSelection; data: Snapshot; onClose: () => void }) {
  if (!selection) return null
  const grant = selection.kind === 'grant' ? data.grants.find(row => row.grant_id === selection.id) : undefined
  const agent = selection.kind === 'agent' ? data.agents.find(row => row.principal_id === selection.id) : undefined
  const operation = selection.kind === 'operation' ? data.operations.find(row => row.operation_id === selection.id) : undefined
  const receipt = selection.kind === 'receipt' ? data.receipts.find(row => row.receipt_id === selection.id) : undefined
  const revocation = selection.kind === 'revocation' ? data.revocations.find(row => row.revocation_id === selection.id) : undefined
  const targetGrant = revocation && data.grants.find(row => row.grant_id === revocation.grant_id)
  const grantOperations = grant ? data.operations.filter(row => row.grant_id === grant.grant_id) : []
  const grantDispatches = grant ? data.dispatches.filter(row => row.grant_id === grant.grant_id) : []
  const grantReceipts = grant ? data.receipts.filter(item => item.scope?.grant_id === grant.grant_id) : []
  const opEvents = operation ? data.events.filter(event => event.seq >= operation.admitted_seq && event.seq <= (operation.terminal_seq ?? operation.admitted_seq + 20)).slice(0, 30) : []
  return <div className="drawer-scrim" role="presentation" onMouseDown={e => e.target === e.currentTarget && onClose()}><aside className="detail-drawer" aria-label="Record details"><div className="drawer-header"><div><span className="eyebrow">Record detail</span><h2>{selection.kind === 'grant' ? 'Authority grant' : selection.kind === 'agent' ? 'Agent identity' : selection.kind === 'operation' ? 'Operation' : selection.kind === 'receipt' ? 'Closure receipt' : 'Revocation'}</h2></div><button className="icon-button" aria-label="Close detail panel" onClick={onClose}><X size={17} /></button></div>
    {grant && <><div className="drawer-status"><StatusBadge state={grant.display_state} /><span>Epoch {grant.epoch}</span></div><DetailField label="Grant ID" value={grant.grant_id} mono /><DetailField label="Principal" value={grant.subject_principal} mono /><DetailField label="Parent grant" value={grant.parent_id ?? 'Independent root grant'} mono /><DetailField label="Run ID" value={grant.run_id} mono /><DetailField label="Issued sequence" value={`#${grant.issued_seq}`} /><DetailField label="Expires" value={dateTime(grant.expires_at)} /><div className="drawer-section"><h3>Granted tool scope</h3><div className="scope-stack">{grant.scopes.map(scope => <span key={scope}><KeyRound size={13} />{scope}</span>)}</div></div><div className="drawer-section"><h3>Lineage</h3><p>{grant.parent_id ? `Delegated from ${grant.parent_id}.` : 'This is an independent root grant.'} {descendantsOf(data.grants, grant.grant_id).size} descendants are present in this snapshot.</p></div><div className="drawer-section"><h3>Connected operations & dispatches</h3>{grantOperations.map(item => <button key={item.operation_id} className="drawer-link-row" onClick={() => window.dispatchEvent(new CustomEvent('gf-open-selection', { detail: { kind: 'operation', id: item.operation_id } }))}><span>{shortId(item.operation_id, 11)} · {item.tool_id}</span><StatusBadge state={item.state}/></button>)}{grantDispatches.map(item => <div key={item.dispatch_id} className="obligation-detail"><span>Dispatch · {shortId(item.dispatch_id, 11)}</span><strong>{item.state}</strong></div>)}{(data.queue_jobs ?? []).filter(item => item.grant_id === grant.grant_id).map(item => <div key={item.job_id} className="obligation-detail"><span>Queue · {shortId(item.job_id, 11)}</span><strong>{item.state}</strong></div>)}{!grantOperations.length && !grantDispatches.length && !(data.queue_jobs ?? []).some(item => item.grant_id === grant.grant_id) && <p>No linked operation or dispatch is present in this bounded snapshot.</p>}</div>{grantReceipts.length > 0 && <div className="drawer-section"><h3>Closure receipts</h3>{grantReceipts.map(item => <button key={item.receipt_id} className="drawer-link-row" onClick={() => window.dispatchEvent(new CustomEvent('gf-open-selection', { detail: { kind: 'receipt', id: item.receipt_id } }))}><span>Revision {item.revision} · seq {item.created_seq}</span><StatusBadge state={item.outcome}/></button>)}</div>}</>}
    {agent && <><div className="drawer-status"><StatusBadge state={agent.status} /><span>{agent.grant_count} associated grants</span></div>{agent.display_name && <DetailField label="Display name" value={agent.display_name} />}{agent.description && <div className="drawer-section"><h3>Description</h3><p className="agent-description">{agent.description}</p></div>}<DetailField label="Principal ID" value={agent.principal_id} mono /><div className="drawer-section"><h3>Associated authority</h3>{data.grants.filter(g => g.subject_principal === agent.principal_id).map(g => <button key={g.grant_id} className="drawer-link-row" onClick={() => window.dispatchEvent(new CustomEvent('gf-open-selection', { detail: { kind: 'grant', id: g.grant_id } }))}><span>{shortId(g.grant_id, 11)} · {g.scopes.length} scopes</span><StatusBadge state={g.display_state} /></button>)}</div></>}
    {operation && <><div className="drawer-status"><StatusBadge state={operation.state} /><span>Admission sequence #{operation.admitted_seq}</span></div><DetailField label="Operation ID" value={operation.operation_id} mono /><DetailField label="Grant" value={operation.grant_id} mono /><DetailField label="Protected route" value={operation.tool_id} /><DetailField label="Terminal sequence" value={operation.terminal_seq ? `#${operation.terminal_seq}` : 'No terminal sequence recorded'} /><div className="drawer-section"><h3>Chronology</h3><div className="timeline">{opEvents.length ? opEvents.map(event => <div key={event.seq} className="timeline-row"><span className="timeline-dot" /><div><strong>{humanize(event.kind)}</strong><small>{dateTime(event.created_at)} · seq {event.seq}</small></div></div>) : <p>No matching event sequence is present in the bounded snapshot.</p>}</div></div><p className="drawer-note">The operation record does not include protected payload content. An absent terminal event is not proof of external cancellation.</p></>}
    {receipt && <><div className="drawer-status"><StatusBadge state={receipt.outcome} /><span>Revision {receipt.revision}</span></div><DetailField label="Receipt ID" value={receipt.receipt_id} mono /><DetailField label="Revocation ID" value={receipt.revocation_id} mono /><DetailField label="Scope grant" value={receipt.scope?.grant_id ?? 'Not recorded'} mono /><DetailField label="Cutoff sequence" value={receipt.cutoff_seq ? `#${receipt.cutoff_seq}` : 'Not recorded'} /><DetailField label="External closure" value={receipt.external_closure ?? 'UNKNOWN / NOT ASSERTED'} />{receipt.route_coverage && <div className="drawer-section"><h3>Route coverage</h3><p>{receipt.route_coverage.cooperative.length} cooperative MCP route(s) included; {receipt.route_coverage.unfenced_mcp.length} unfenced MCP route(s) remain outside closure.</p>{receipt.route_coverage.unfenced_mcp.map(route => <div className="obligation-detail" key={route}><span>Unfenced MCP route</span><strong>{route}</strong></div>)}</div>}<div className="drawer-section"><h3>Unresolved obligations</h3>{Object.entries(receipt.obligations).map(([key, value]) => <div className="obligation-detail" key={key}><span>{humanize(key)}</span><strong>{String(typeof value === 'object' ? JSON.stringify(value) : value)}</strong></div>)}{!Object.keys(receipt.obligations).length && <p>No obligation detail is recorded in this snapshot.</p>}</div>{receipt.cooperative_fences?.length ? <div className="drawer-section"><h3>Cooperative sink fences</h3>{receipt.cooperative_fences.map(fence => <div className="obligation-detail" key={`${fence.sink_id}:${fence.grant_id}`}><span>{fence.sink_id} · epoch {fence.target_epoch}</span><strong>{fence.state}{fence.last_error ? ` · ${fence.last_error}` : ''}</strong></div>)}</div> : null}<div className="drawer-section"><h3>Effect observations</h3><p>Local transaction effects: {receipt.historical_effect_counts.after ?? 0} after cutoff. Independently observed remote effects: {receipt.observed_remote_effects?.length ?? 0}; relative ordering: {receipt.observed_remote_effects?.some(effect => effect.relative_to_broker_cutoff === 'UNORDERED') ? 'unordered' : 'not established'}.</p>{receipt.observed_remote_effects?.map(effect => <div className="obligation-detail" key={effect.evidence_id ?? effect.dispatch_id}><span>{effect.effect_id ? shortId(effect.effect_id, 11) : shortId(effect.dispatch_id ?? 'dispatch', 11)}</span><strong>{effect.relative_to_broker_cutoff ?? 'Observed; ordering unavailable'}</strong></div>)}</div><div className="drawer-section"><h3>Evidence reasons</h3><div className="scope-stack">{receipt.reason_codes.map(code => <span className="warning-chip" key={code}><CircleHelp size={13} />{humanize(code)}</span>)}</div></div><div className="drawer-section"><h3>Revision history</h3><div className="timeline">{data.receipts.filter(item => item.revocation_id === receipt.revocation_id).sort((a, b) => a.revision - b.revision).map(revision => <div key={revision.receipt_id} className="timeline-row"><span className="timeline-dot" /><div><strong>Revision {revision.revision} · {revision.outcome}</strong><small>Sequence {revision.created_seq} · {revision.reason_codes.join(', ') || 'No reason code'}</small></div></div>)}</div></div><div className="drawer-section"><h3>Verification limits</h3><p>{receipt.outcome === 'UNKNOWN' ? 'An external terminal result cannot be established. A timeout, cancellation request, or ordinary tool response does not close this obligation.' : receipt.outcome === 'PARTIAL' ? 'At least one closure dimension remains open. Review each obligation and evidence source.' : 'This outcome is scoped to the receipt predicate and recorded sink. It does not prove universal external closure.'}</p></div><details className="raw-details"><summary>Developer view · receipt fields</summary><pre>{JSON.stringify(receipt, null, 2)}</pre></details></>}
    {revocation && <><div className="drawer-status"><StatusBadge state="REVOKED" /><span>Cutoff sequence #{revocation.cutoff_seq}</span></div><DetailField label="Revocation ID" value={revocation.revocation_id} mono /><DetailField label="Affected grant" value={revocation.grant_id} mono /><DetailField label="Principal" value={revocation.subject_principal} mono /><DetailField label="Epoch" value={String(revocation.target_epoch)} /><DetailField label="Recorded at" value={dateTime(revocation.requested_at)} /><div className="drawer-section"><h3>External effect status</h3><p>{data.receipts.find(r => r.revocation_id === revocation.revocation_id)?.outcome ?? 'No receipt available'} — the authority cutoff and external effect outcome are separate facts.</p></div>{targetGrant?.parent_id && <DetailField label="Parent grant" value={targetGrant.parent_id} mono />}</>}
    <div className="drawer-footer"><LockKeyhole size={14} /> Read-only inspection · no authority changes available here</div></aside></div>
}

function DetailField({ label, value, mono = false }: { label: string; value: string; mono?: boolean }) {
  return <div className="detail-field"><small>{label}</small><strong className={mono ? 'mono-value' : ''} title={value}>{value}</strong></div>
}

function AuthGate({ onLogin, error }: { onLogin: (code: string) => Promise<void>; error: string }) {
  const [code, setCode] = useState(''); const [busy, setBusy] = useState(false)
  async function submit(e: FormEvent) { e.preventDefault(); setBusy(true); try { await onLogin(code) } finally { setBusy(false); setCode('') } }
  return <div className="auth-screen"><div className="auth-card"><div className="brand-mark large"><ShieldCheck size={22} /></div><span className="eyebrow">LOCAL OPERATOR SESSION</span><h1>Connect to your Broker</h1><p>Enter the one-time code printed in the terminal running <code>grantfence console</code>. It is exchanged for a short-lived, HttpOnly browser session.</p><form onSubmit={submit}><label htmlFor="session-code">One-time session code</label><input id="session-code" type="password" autoComplete="off" required value={code} onChange={e => setCode(e.target.value)} /><Button variant="primary" disabled={busy}>{busy ? 'Connecting…' : 'Connect securely'}<ChevronRight size={16} /></Button>{error && <div className="auth-error"><AlertCircle size={15} />{error}</div>}</form><div className="auth-boundary"><LockKeyhole size={14} /> Broker token stays in the local console process. No credential enters browser storage.</div></div></div>
}

export default function App() {
  const [mode, setMode] = useState<Mode>('live'); const [page, setPage] = useState<PageId>('overview'); const [selection, setSelection] = useState<PanelSelection>(null); const [moreOpen, setMoreOpen] = useState(false)
  const [mutationUnlocked, setMutationUnlocked] = useState(false)
  const [flowLibrary, setFlowLibrary] = useState<FlowLibrary | null>(null)
  const [collapsed, setCollapsed] = useState(false); const [theme, setTheme] = useState<'dark' | 'light'>(() => localStorage.getItem('gf-theme') === 'light' ? 'light' : 'dark'); const [refreshSeconds, setRefreshSecondsState] = useState(() => Number(localStorage.getItem('gf-refresh-seconds') ?? '5')); const [authError, setAuthError] = useState('')
  const queryClient = useQueryClient()
  const snapshotQuery = useQuery({ queryKey: ['snapshot'], queryFn: fetchSnapshot, enabled: mode === 'live', refetchInterval: mode === 'live' && refreshSeconds > 0 ? refreshSeconds * 1000 : false, refetchIntervalInBackground: false, retry: false })
  const data = mode === 'demo' ? demoSnapshot : snapshotQuery.data
  const authRequired = (snapshotQuery.error as Error & { status?: number } | null)?.status === 401 && !snapshotQuery.data
  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('gf-theme', theme) }, [theme])
  const setRefreshSeconds = (value: number) => { setRefreshSecondsState(value); localStorage.setItem('gf-refresh-seconds', String(value)) }
  useEffect(() => { if (page !== 'authority' || flowLibrary) return; let active = true; import('@xyflow/react').then(module => { if (active) setFlowLibrary(module) }); return () => { active = false } }, [page, flowLibrary])
  useEffect(() => { const handler = (event: Event) => setSelection((event as CustomEvent<PanelSelection>).detail); window.addEventListener('gf-open-selection', handler); return () => window.removeEventListener('gf-open-selection', handler) }, [])
  const navigate = (id: PageId) => { setPage(id); setSelection(null); setMoreOpen(false); document.querySelector('main')?.scrollTo({ top: 0 }) }
  async function login(code: string) {
    setAuthError('')
    try {
      const response = await fetch('/session', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }) })
      if (!response.ok) throw new Error(response.status === 401 ? 'Code is invalid or already used. Restart the console for a new code.' : `Could not create session (${response.status}).`)
      await queryClient.invalidateQueries({ queryKey: ['snapshot'] })
      const result = await queryClient.fetchQuery({ queryKey: ['snapshot'], queryFn: fetchSnapshot, staleTime: 0 })
      if (!result) throw new Error('Broker snapshot was empty.')
    } catch (error) { setAuthError(error instanceof Error ? error.message : 'Session could not be established.') }
  }

  if (mode === 'live' && !data && authRequired) {
    return <div className="app-root" data-theme={theme}><AuthGate onLogin={login} error={authError} /><div className="auth-mode-switch"><button onClick={() => setMode('demo')}>Open clearly labeled Demo Mode</button></div></div>
  }
  if (mode === 'live' && !data && snapshotQuery.isError) {
    return <div className="app-root" data-theme={theme}><div className="connection-error"><div className="brand-mark large"><ShieldAlert size={22}/></div><span className="eyebrow">BROKER CONNECTION</span><h1>Snapshot unavailable</h1><p>{(snapshotQuery.error as Error)?.message || 'The Broker did not return a valid snapshot within 6 seconds.'}</p><Button variant="primary" onClick={() => void snapshotQuery.refetch()}>Retry Broker connection</Button><button onClick={() => setMode('demo')}>Open isolated Demo Mode</button></div></div>
  }
  if (!data) return <div className="app-root" data-theme={theme}><div className="loading-screen" role="status"><div className="spinner" /><p>Loading Broker snapshot…</p><div className="loading-skeleton"><span/><span/><span/></div></div></div>
  const FlowProvider = flowLibrary?.ReactFlowProvider

  return <div className={`app-root ${collapsed ? 'nav-collapsed' : ''}`} data-theme={theme}>
    <aside className="sidebar"><div className="brand-row"><span className="brand-mark"><ShieldCheck size={19} strokeWidth={2.1} /></span>{!collapsed && <><span className="brand-name">GrantFence</span><span className="brand-alpha">LOCAL</span></>}<button className="collapse-button" aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'} title={collapsed ? 'Expand navigation' : 'Collapse navigation'} onClick={() => setCollapsed(!collapsed)}>{collapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}</button></div>
      <button className={`workspace-switcher ${collapsed ? 'compact' : ''}`} title="Local workspace"><span className="workspace-icon">G</span>{!collapsed && <><span><strong>Local workspace</strong><small>{mode === 'demo' ? 'Synthetic Demo Mode' : 'GrantFence Runtime'}</small></span><ChevronDown size={14} /></>}</button>
      <nav className="primary-nav" aria-label="Primary navigation">{['Workspace', 'Operate', 'System'].map(group => <div className="nav-group" key={group}><span className="nav-group-label">{!collapsed && group}</span>{nav.filter(item => item.group === group).map(item => { const Icon = item.icon; return <button key={item.id} title={collapsed ? item.label : undefined} aria-current={page === item.id ? 'page' : undefined} className={`nav-item ${page === item.id ? 'active' : ''}`} onClick={() => navigate(item.id)}><Icon size={17} strokeWidth={1.8} /><span>{item.label}</span>{item.id === 'receipts' && data.receipts.some(r => r.outcome === 'UNKNOWN') && <i className="nav-alert" />}</button>})}</div>)}</nav>
      <div className="sidebar-bottom"><div className={`sidebar-boundary ${collapsed ? 'compact' : ''}`}><span className="boundary-icon"><LockKeyhole size={15} /></span>{!collapsed && <span><strong>{mutationUnlocked ? 'Mutation session active' : 'Read-only session'}</strong><small>{mutationUnlocked ? 'Broker-backed revoke · expires in 5 min' : 'Authority changes disabled'}</small></span>}</div><button className="profile-row" title="Operator session"><span className="operator-avatar">OP</span>{!collapsed && <span><strong>Operator session</strong><small>Local · authenticated</small></span>}<MoreHorizontal size={16} /></button></div>
    </aside>
    <div className="main-shell"><header className="topbar"><div className="breadcrumb"><span>GrantFence</span><ChevronRight size={14} /><strong>{nav.find(item => item.id === page)?.label}</strong></div><div className="topbar-actions"><div className={`connection-pill ${mode === 'demo' ? 'demo-pill' : snapshotQuery.isError ? 'disconnected' : 'connected'}`}><i />{mode === 'demo' ? 'DEMO FIXTURE' : snapshotQuery.isError ? 'STALE / DISCONNECTED' : 'LIVE BROKER'}</div>{mode === 'live' && <button className="demo-launch" onClick={() => setMode('demo')}><Activity size={13} />Demo</button>}<span className="readonly-top"><LockKeyhole size={12} /> {mutationUnlocked ? 'CONTROL SESSION' : 'READ ONLY'}</span><span className="topbar-divider" /><Button size="sm" variant="ghost" className="theme-toggle" aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}</Button><Button size="sm" variant="secondary" className="refresh-button" disabled={mode === 'live' && snapshotQuery.isFetching} onClick={() => mode === 'live' ? snapshotQuery.refetch() : undefined}><RefreshCw size={14} className={snapshotQuery.isFetching ? 'spin' : ''} /><span>Refresh</span></Button><button className="mobile-menu icon-button" aria-label="Open menu" onClick={() => setMoreOpen(!moreOpen)}><Menu size={19} /></button></div></header>
      {snapshotQuery.isError && mode === 'live' && <div className="stale-banner"><AlertCircle size={15} />{(snapshotQuery.error as Error)?.message || 'Broker refresh failed.'} The data below is the last successful snapshot from {dateTime(data.observed_at)}. <button onClick={() => snapshotQuery.refetch()}>Retry</button></div>}
      {mode === 'demo' && <div className="demo-banner"><span className="demo-banner-icon"><Activity size={14} /></span><strong>DEMO MODE</strong><span>Synthetic fixture data · not connected to the live Broker · never mixed with runtime data</span><Button size="sm" onClick={() => { setMode('live'); setPage('overview') }}>Return to live view</Button></div>}
      <main className="content-area" id="main-content" tabIndex={-1}>
        {page === 'overview' && <Overview data={data} open={setSelection} navigate={navigate} mode={mode} />}
        {page === 'agents' && <AgentsPage data={data} open={setSelection} />}
        {page === 'authority' && (FlowProvider && flowLibrary ? <FlowProvider><AuthorityPage data={data} open={setSelection} Flow={flowLibrary} /></FlowProvider> : <div className="chart-loading">Loading authority explorer…</div>)}
        {page === 'operations' && <OperationsPage data={data} open={setSelection} />}
      {page === 'revocations' && <RevocationsPage data={data} open={setSelection} mode={mode} refresh={() => { void snapshotQuery.refetch() }} onControlSession={setMutationUnlocked} />}
        {page === 'receipts' && <ReceiptsPage data={data} open={setSelection} />}
        {page === 'replay' && <IncidentReplay data={data} open={setSelection} />}
        {page === 'integrations' && <IntegrationsPage data={data} />}
        {page === 'settings' && <SettingsPage data={data} mode={mode} refreshSeconds={refreshSeconds} setRefreshSeconds={setRefreshSeconds} theme={theme} setTheme={setTheme} />}
        <footer className="page-footer"><span><ShieldCheck size={14} /> GrantFence · Local authority control plane</span><span>Snapshot-based · bounded records · no payloads</span></footer>
      </main>
      {moreOpen && <div className="mobile-more-menu">{nav.filter(item => ['receipts', 'replay', 'integrations', 'settings'].includes(item.id)).map(item => { const Icon = item.icon; return <button key={item.id} onClick={() => navigate(item.id)}><Icon size={16} />{item.label}</button>})}</div>}
      <nav className="mobile-nav" aria-label="Mobile navigation">{nav.slice(0, 5).map(item => { const Icon = item.icon; return <button key={item.id} aria-label={item.label} aria-current={page === item.id ? 'page' : undefined} className={page === item.id ? 'active' : ''} onClick={() => navigate(item.id)}><Icon size={19} /><span>{item.label.split(' ')[0]}</span></button>})}<button aria-label="More pages" aria-expanded={moreOpen} onClick={() => setMoreOpen(!moreOpen)}><MoreHorizontal size={19} /><span>More</span></button></nav>
    </div>
    <Drawer selection={selection} data={data} onClose={() => setSelection(null)} />
  </div>
}
