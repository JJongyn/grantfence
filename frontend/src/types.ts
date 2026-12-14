export type GrantState = 'ACTIVE' | 'REVOKED' | 'EXPIRED' | 'UNKNOWN'
export interface Agent { principal_id: string; status: string; grant_count: number; display_name?: string; description?: string }
export interface Grant {
  grant_id: string; run_id: string; subject_principal: string; parent_id: string | null
  scopes_json?: string; scopes: string[]; epoch: number; expires_at: number; state: string
  display_state: GrantState; issued_seq: number; revoked_seq: number | null; principal_status: string
}
export interface ToolRoute { tool_id: string; effect_class: string; route_kind: string; route_revision: number; schema_hash: string }
export interface Operation { operation_id: string; grant_id: string; tool_id: string; state: string; admitted_seq: number; terminal_seq: number | null }
export interface Dispatch { dispatch_id: string; grant_id: string; tool_id: string; state: string; reserve_seq: number; evidence_id: string | null }
export interface RuntimeInfo { grantfence_version: string; database_schema_version: number; database_journal_mode: string; transport: string }
export interface Receipt {
  receipt_id: string; revocation_id: string; revision: number; outcome: 'CLOSED' | 'PARTIAL' | 'UNKNOWN'
  created_seq: number; cutoff_seq: number | null; scope: { grant_id?: string; descendants?: string[] } | null
  reason_codes: string[]; obligations: Record<string, unknown>; dimensions: Record<string, unknown>
  route_coverage?: { cooperative: string[]; unfenced_mcp: string[] }
  historical_effect_counts: Record<string, number>
  external_closure?: string
  cooperative_fences?: { sink_id: string; grant_id: string; target_epoch: number; state: string; attempts: number; last_error: string | null; ack_digest: string | null }[]
  observed_remote_effects?: { dispatch_id?: string; evidence_id?: string; effect_id?: string; effect_committed_at?: number; relative_to_broker_cutoff?: string }[]
}
export interface Event { seq: number; kind: string; subject_id: string; created_at: number }
export interface Revocation {
  revocation_id: string; grant_id: string; target_epoch: number; cutoff_seq: number; requested_at: number
  subject_principal: string; parent_id: string | null
}
export interface Snapshot {
  schema_version: 1; source: string; observed_at: number; snapshot_seq?: number
  bounds?: Record<string, { total: number; included: number; complete: boolean }>
  runtime: RuntimeInfo
  status: Record<string, number>; grants: Grant[]; agents: Agent[]; tools: ToolRoute[]
  operations: Operation[]; dispatches: Dispatch[]; receipts: Receipt[]; revocations: Revocation[]
  queue_obligations: { state: string; count: number }[]; queue_jobs?: QueueJob[]; events: Event[]
  cooperative_closure?: {
    routes: { tool_id: string; sink_id: string; route_revision: number; descriptor_hash: string; capability: string }[]
    obligations_by_state: Record<string, number>; fences_by_state: Record<string, number>
    current_enforcement?: { sink_id: string; grant_id: string; revocation_id: string; state: 'VERIFIED' | 'UNKNOWN' | 'MISMATCH' | 'QUARANTINED'; checked_at: number; last_successful_at: number | null; fence_generation: number | null; route_manifest_digest: string; detail_code: string }[]
    current_verification_max_age_seconds?: number
    trusted_sinks: number; scope: string
  }
}
export interface QueueJob { job_id: string; grant_id: string; tool_id: string; state: string; attempt: number; dispatch_id: string | null; lease_generation: number; lease_until: number | null }
