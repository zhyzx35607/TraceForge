export type View = 'runs' | 'projects' | 'memories' | 'evaluation' | 'compare' | 'trace_compare' | 'service_map' | 'request_bookmarks' | 'live_tail' | 'error_groups' | 'route_latency'
export type DetailTab = 'overview' | 'evidence' | 'swarm' | 'patch' | 'verification' | 'events'
export type Project = { id: string; name: string; root: string; test_command: string[]; runner: 'docker' | 'local'; trusted: boolean; github_repo?: string | null; created_at: string }
export type Evidence = { id: string; source: string; path: string; line_start: number; line_end: number; content: string; score: number; kind: string; sha256: string; partial_line?: boolean }
export type Patch = { path: string; before: string; after: string; reason: string; evidence_ids: string[] }
export type Diagnosis = { summary: string; root_cause: string; evidence_ids: string[]; confidence: string; limitations: string[]; patches: Patch[] }
export type TestCounts = { framework: string; executed: number; passed: number; failed: number; skipped: number }
export type TestResult = { exit_code: number | null; stdout: string; stderr: string; duration_ms: number; timed_out?: boolean; tests?: TestCounts | null }
export type Verification = { baseline?: TestResult; patched?: TestResult; regression_fixed: boolean; artifact_path?: string | null; diff: string; runner: string; confidence?: string | null; limitations?: string[] | null }
export type BenchmarkReport = { available: boolean; kind?: string; generated_at?: string; [key: string]: unknown }
export type Run = { id: string; project_id: string; title: string; query: string; mode: 'replay' | 'live' | 'investigate'; status: string; state: { evidence?: Evidence[]; diagnosis?: Diagnosis; verification?: Verification; usage?: Record<string, unknown>; provider_identity?: { model: string; api_style: string }; patch_digest?: string; approval?: { decision: string; patch_digest: string }; swarm?: { branches: SwarmBranch[]; candidates: SwarmCandidate[] }; symbol_traces?: SymbolTrace[]; [key: string]: unknown }; created_at: string; updated_at: string; error?: string | null }
export type TraceEvent = { id: number; run_id: string; kind: string; payload: Record<string, unknown>; created_at: string }
export type Health = { status: string; version: string; provider: { configured: boolean; model: string; api_style: string }; capabilities: { docker_available: boolean; demo_only?: boolean }; allowed_roots: string[] }
export type Metrics = { total_runs: number; completed_runs: number; verified_fixes: number; failed_runs: number; approval_pending: number; provider_calls: number; input_tokens: number; output_tokens: number }
export type Memory = { id?: string; project_id: string; run_id: string; summary: string; evidence_ids: string[]; created_at: string }
export type SwarmBranch = {
  id: string
  hypothesis: string
  status: string
  evidence_ids: string[]
  usage: Record<string, unknown>
  diagnosis?: Diagnosis | null
  patch_digest?: string | null
}

export type SwarmCandidate = {
  branch_id: string
  patch_digest: string
  diagnosis: Diagnosis
  score: number
}

export type SymbolNode = { id: string; name: string; path: string; line: number }
export type SymbolTrace = {
  symbol: string
  nodes: SymbolNode[]
  edges: { source: string; target: string }[]
  evidence_ids: string[]
}

export type IncidentCase = {
  id: string
  title: string
  language: string
  category: string
  expected: 'repair' | 'abstain'
  tamper_control: boolean
}

export type ServiceMapNode = { id: string; service: string; spans: number }
export type ServiceMapEdge = {
  id: string; source: string; target: string; relation: 'observed' | 'observed_parent' | 'missing_parent'
  calls: number; errors: number; trace_count: number
  client_duration_ms: { count: number; total?: number | null; min: number | null; average: number | null; max: number | null }
}
export type ServiceMapData = { nodes: ServiceMapNode[]; edges: ServiceMapEdge[]; span_count: number }
export type ServiceCall = {
  trace_id: string; span_id: string; client_span_id: string | null; server_span_ids: string[]; span_ids: string[]
  started_at_unix_nano: number; started_at: string; name: string; error: boolean; duration_ms: number | null
  duration_source: 'client span' | null
}
export type ServiceTraceSpan = {
  trace_id: string; span_id: string; parent_span_id: string | null; service: string; name: string; kind_name: string
  start_time_unix_nano: number; end_time_unix_nano: number; status_code: number; http_status_code: number | null
  grpc_status_code: number | null; error: boolean; error_message?: string | null
  attributes?: Record<string, unknown> | Array<{ key: string; value?: unknown }>
  events?: Array<{ name?: string; time_unix_nano?: number; attributes?: unknown }>
  http_request?: Record<string, unknown> | null
  http_response?: Record<string, unknown> | null
  http_repro_available?: boolean
  bookmarked?: boolean; labels?: string[]; note?: string; severity?: InvestigationSeverity; span_notes?: SpanNote[]
}
export type SpanNote = { id: string; trace_id?: string; span_id?: string; body: string; created_at: string; updated_at: string }
export type TraceWaterfallProjection = {
  trace_id: string
  start_time_unix_nano: number
  end_time_unix_nano: number
  duration_ns: number
  rows: Array<{ span_id: string; parent_span_id: string | null; depth: number; children: string[]; duration_ns: number; matches_filter: boolean }>
  parallel_intervals: Array<{ start_time_unix_nano: number; end_time_unix_nano: number; duration_ns: number; span_ids: string[] }>
}
export type RequestBookmark = {
  trace_id: string
  started_at: string | null
  entry_service: string | null
  status: string | null
  http_status_code: number | null
  duration_ms: number | null
  path: string | null
  note: string
  created_at: string
  updated_at: string
}
export type ServiceTimingSummary = { service: string; calls: number; total_duration_ns: number; average_duration_ns: number }
export type TraceServiceTiming = {
  trace_id: string
  services: ServiceTimingSummary[]
  selected_service: string | null
  requests: ServiceTraceSpan[]
}
export type InvestigationSeverity = 'low' | 'medium' | 'high' | 'critical'
export type InvestigationSpanRef = { trace_id: string; span_id: string }
export type SpanBookmark = InvestigationSpanRef & {
  service: string; name: string; duration_ms: number; trace_time: string
  start_time_unix_nano: number; end_time_unix_nano: number; note: string; labels: string[]
  severity: InvestigationSeverity; bookmarked: true
}
export type SpanBookmarkList = { bookmarks: SpanBookmark[]; services: string[] }
export type InvestigationSpan = ServiceTraceSpan & { source_url?: string | null }
export type Investigation = {
  id: string; title: string; owner: string; span_ids: InvestigationSpanRef[]; spans: InvestigationSpan[]
  created_at: string; updated_at: string
}
export type LiveTrace = {
  trace_id: string
  operation: string
  services: string[]
  status: 'error' | 'ok' | string
  error?: boolean
  span_count: number
  started_at: string
  latency_ms: number | null
  duration_ms?: number | null
  arrived_at?: string
  is_new?: boolean
  detail_url?: string | null
  investigation_id?: string | null
  investigation_url?: string | null
}
export type LiveTailResponse = {
  traces: LiveTrace[]
  cursor: string | null
  selected_trace_id?: string | null
  selected_trace?: LiveTrace | null
}
