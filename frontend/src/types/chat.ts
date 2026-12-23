export interface Session {
  id: string
  name: string
  updated_at: string
}

export type Sample = 'u1' | 'u2' | 'u3'
export type Scenario = 'alarm-error' | 'alarm-timeout' | 'conflict'
export type Mode = 'replay' | 'live'
export interface Demo {
  mode: Mode
  variant: 'A' | 'B' | 'C' | 'auto'
  today: string
  source: string
  retention_days: number
  samples: Record<Sample, string>
  scenarios: Scenario[]
  traceable_parts: string[]
}

export type Status = 'queued' | 'running' | 'stopping' | 'completed' | 'partial' | 'cancelled'
  | 'failed' | 'interrupted' | 'timed_out' | 'budget_exhausted' | 'clarification'

export interface Scope {
  date_basis?: 'working_day' | 'result_date'
  date?: string
  startDate?: string
  endDate?: string
  shiftId?: number
  locationId?: string
  locationPrefix?: string
  identNo?: string
  limit?: number
  offset?: number
  byDevice?: boolean
}

export interface Step {
  label: string
  tool?: string
  scope?: Scope
  status: Status
  duration_ms?: number
  attempt?: number
}

export interface Run {
  run_id: string
  session_id: string
  seq: number
  status: Status
  question: string
  session_name: string
  sample_id: Sample | Scenario | null
  retry_of: string | null
  created_at: string
  mode: Mode
  variant: Exclude<Demo['variant'], 'auto'> | null
  scope: Scope
  previous: string | null
  intent: 'U1' | 'U2' | 'U3' | null
  notice: string
  needs_scope: boolean
  reference?: Pick<Run, 'run_id' | 'mode' | 'variant'> & { id: string, claim: Claim }
  capability?: { operations: false }
  has_report: boolean
  steps: Step[]
}

type Value = number | boolean | string | null

export interface Claim {
  subject: string
  section: 'production' | 'comparison' | 'alarms' | 'trace' | 'trend'
  metric: string
  value: Value
  values?: Value[]
  unit: string
  kind: 'observed' | 'derived'
  formula: string | null
  evidence_ids: string[]
}

export interface Report {
  run_id: string
  status: 'completed' | 'partial'
  claims: Claim[]
  limitations: string[]
}

export interface Evidence {
  run_id: string
  id: string
  scope: Scope
  source: string
  source_path: string
  tool: string
  subject: string | null
  value: Value
  unit: string
  metric: string
  basis: 'source_aggregate' | 'source_record'
  fetched_at: string
}

export interface RequestBody {
  session_id: string
  client_request_id: string
  question?: string
  sample_id?: Sample | Scenario
  retry_of?: string
}
