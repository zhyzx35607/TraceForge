import { type FormEvent, useEffect, useRef, useState } from 'react'
import { AlertCircle, ArrowRight, Bookmark, Check, Clock3, FileJson2, LoaderCircle, Pencil, Plus, RotateCcw, Search, Share2, Trash2, X, ZoomIn, ZoomOut } from 'lucide-react'
import { api, downloadTraceIncidentReport, importTraceFile, TOKEN_KEY } from './api'
import ReproCaseEditor from './ReproCaseEditor'
import TraceWaterfall from './TraceWaterfall'
import TraceFlamegraph from './TraceFlamegraph'
import type { InvestigationSeverity, InvestigationSpanRef, RequestBookmark, ServiceCall, ServiceMapData, ServiceMapEdge, ServiceTraceSpan, TraceServiceTiming, TraceWaterfallProjection } from './types'
import ServiceTimingSummary from './ServiceTimingSummary'
import './service-map.css'

type EdgeDetails = { edge: ServiceMapEdge; calls: ServiceCall[]; trace_ids: string[] }
type TraceDetails = { trace_id: string; spans: ServiceTraceSpan[]; waterfall?: TraceWaterfallProjection; bookmark?: RequestBookmark | null }
type ImportResult = { import_id: string; accepted: number; rejected: number; summary: Record<string, number> }
type TraceSearchFilters = { service: string; search: string; from: string; until: string; status: '' | 'error' | 'ok' }
type RequestSearchFilters = { path: string; statusCode: string; minDuration: string; maxDuration: string }
type MatchingTrace = { trace_id: string; span_count: number; services: string[]; started_at: string }
type MatchingRequest = { trace_id: string; started_at: string; path: string | null; http_status_code: number | null; duration_ms: number; entry_service: string; bookmarked?: boolean; bookmark_note?: string }
type TraceSearchResult = { traces: MatchingTrace[]; total: number; results?: MatchingRequest[]; results_total?: number }
type SavedQuery = { id: string; name: string; filters: Partial<TraceSearchFilters>; result_count: number; updated_at: string }
type HeatMetric = 'calls' | 'total_duration' | 'average_duration'
type IncidentTimelineNode = {
  span_id: string
  name: string
  component?: string | null
  duration_us?: number | null
  slow?: boolean
  error?: boolean
  messages?: string[]
  error_messages?: string[]
  children?: IncidentTimelineNode[]
}
type IncidentReport = {
  source: string
  trace_ids: string[]
  duration_us?: number
  duration?: string
  request?: { method?: string | null; path?: string | null; status?: number | null; status_code?: number | null; name?: string | null; service?: string | null } | null
  outcome: string
  outcome_recorded: boolean
  span_count: number
  error_count: number
  slow_count: number
  slow_ms: number
  timeline: IncidentTimelineNode[]
  diagnostics: string[]
  summary: string
}
const SHARE_REPORT_FIELDS = [
  { key: 'authorization', label: '授权头' },
  { key: 'cookies', label: 'Cookie' },
  { key: 'query', label: '查询参数' },
  { key: 'client_address', label: '客户端地址' },
  { key: 'request_body', label: '请求体' },
  { key: 'user_agent', label: 'User-Agent' },
] as const
const DEFAULT_HIDDEN_REPORT_FIELDS = ['authorization', 'cookies', 'client_address']

function formatDuration(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${value.toFixed(2)} ms`
}

function IncidentTimeline({ nodes }: { nodes: IncidentTimelineNode[] }) {
  return <ol className="incident-report-timeline">{nodes.map(node => <li key={node.span_id} className={node.error ? 'incident-report-error' : ''}>
    <div className="incident-report-span-heading"><strong>{node.name || 'Span'}</strong><span>{node.component || '未知服务'} · {node.duration_us == null ? '耗时未知' : formatDuration(node.duration_us / 1000)}{node.slow ? ' · 慢调用' : ''}{node.error ? ' · 异常' : ''}</span></div>
    {[...(node.error_messages || []), ...(node.messages || [])].map((message, index) => <p className="incident-report-message" key={`${node.span_id}-message-${index}`}>{message}</p>)}
    {node.children?.length ? <IncidentTimeline nodes={node.children}/> : null}
  </li>)}</ol>
}

function totalDuration(edge: ServiceMapEdge) {
  const duration = edge.client_duration_ms
  if (!duration.count) return null
  return duration.total ?? (duration.average === null ? null : duration.average * duration.count)
}

function heatValue(edge: ServiceMapEdge, metric: HeatMetric) {
  if (metric === 'calls') return edge.calls
  return (metric === 'total_duration' ? totalDuration(edge) : edge.client_duration_ms.average) ?? 0
}

function rangeQuery(from: string, until: string) {
  const query = new URLSearchParams()
  if (from && Number.isFinite(Date.parse(from))) query.set('after', String(Date.parse(from) / 1000))
  if (until && Number.isFinite(Date.parse(until))) query.set('before', String(Date.parse(until) / 1000))
  return query.toString() ? `?${query}` : ''
}

function serviceMapQuery(from: string, until: string, traceIds: string[], scopeToTraces: boolean) {
  const query = new URLSearchParams(rangeQuery(from, until).slice(1))
  if (scopeToTraces) traceIds.forEach(traceId => query.append('trace_id', traceId))
  return query.toString() ? `?${query}` : ''
}

function traceSearchQuery(filters: TraceSearchFilters, requestFilters: RequestSearchFilters) {
  const query = new URLSearchParams()
  if (filters.service.trim()) query.set('service', filters.service.trim())
  if (filters.search.trim()) query.set('search', filters.search.trim())
  const after = epochSeconds(filters.from)
  const before = epochSeconds(filters.until)
  if (after) query.set('after', after)
  if (before) query.set('before', before)
  if (filters.status) query.set('status', filters.status)
  if (requestFilters.path.trim()) query.set('path', requestFilters.path.trim())
  if (requestFilters.statusCode.trim()) query.set('status_code', requestFilters.statusCode.trim())
  if (requestFilters.minDuration.trim()) query.set('min_duration_ms', requestFilters.minDuration.trim())
  if (requestFilters.maxDuration.trim()) query.set('max_duration_ms', requestFilters.maxDuration.trim())
  return query.toString() ? `?${query}` : ''
}

function epochSeconds(value: string) {
  const timestamp = Date.parse(value)
  return Number.isFinite(timestamp) ? String(Math.floor(timestamp / 1000)) : ''
}

function localDateTimeFromEpoch(value: string | null) {
  if (!value?.trim()) return ''
  const seconds = Number(value)
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  const date = new Date(seconds * 1000)
  return Number.isFinite(date.getTime()) ? localDateTime(date.toISOString()) : ''
}

function sharedQueryFilters(): TraceSearchFilters {
  const params = new URLSearchParams(window.location.search)
  const status = params.get('status')
  return {
    service: params.get('service') || '',
    search: params.get('search') || '',
    from: localDateTimeFromEpoch(params.get('after')),
    until: localDateTimeFromEpoch(params.get('before')),
    status: status === 'error' || status === 'ok' ? status : '',
  }
}

function sharedRequestFilters(): RequestSearchFilters {
  const params = new URLSearchParams(window.location.search)
  return {
    path: params.get('path') || '',
    statusCode: params.get('status_code') || '',
    minDuration: params.get('min_duration_ms') || '',
    maxDuration: params.get('max_duration_ms') || '',
  }
}

function shareUrl(filters: TraceSearchFilters, requestFilters: RequestSearchFilters) {
  const params = new URLSearchParams({ view: 'service_map' })
  if (filters.service.trim()) params.set('service', filters.service.trim())
  if (filters.search.trim()) params.set('search', filters.search.trim())
  const after = epochSeconds(filters.from)
  const before = epochSeconds(filters.until)
  if (after) params.set('after', after)
  if (before) params.set('before', before)
  if (filters.status) params.set('status', filters.status)
  if (requestFilters.path.trim()) params.set('path', requestFilters.path.trim())
  if (requestFilters.statusCode.trim()) params.set('status_code', requestFilters.statusCode.trim())
  if (requestFilters.minDuration.trim()) params.set('min_duration_ms', requestFilters.minDuration.trim())
  if (requestFilters.maxDuration.trim()) params.set('max_duration_ms', requestFilters.maxDuration.trim())
  return `${window.location.origin}/?${params}`
}

function traceCompareUrl(side: 'baseline_trace_id' | 'current_trace_id', traceId: string) {
  return `/?view=trace_compare&${side}=${encodeURIComponent(traceId)}`
}

function utcDateTime(value: string) {
  if (!value) return ''
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? date.toISOString() : ''
}

function localDateTime(value: string) {
  if (!value) return ''
  const date = new Date(value)
  return Number.isFinite(date.getTime())
    ? new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
    : ''
}

function point(index: number, count: number) {
  const angle = -Math.PI / 2 + (index * Math.PI * 2) / Math.max(count, 1)
  return { x: 390 + Math.cos(angle) * 290, y: 218 + Math.sin(angle) * 142 }
}

export default function ServiceMap({ refreshKey = 0, selectedSpanIds = [], onToggleSpan, openTarget, onBookmarkChange }: {
  refreshKey?: number
  selectedSpanIds?: InvestigationSpanRef[]
  onToggleSpan?: (span: InvestigationSpanRef) => void
  openTarget?: (InvestigationSpanRef & { requestId: number }) | null
  onBookmarkChange?: () => void
}) {
  const fileInput = useRef<HTMLInputElement>(null)
  const [data, setData] = useState<ServiceMapData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [initialFilters] = useState(sharedQueryFilters)
  const [initialRequestFilters] = useState(sharedRequestFilters)
  const [service, setService] = useState(initialFilters.service)
  const [search, setSearch] = useState(initialFilters.search)
  const [from, setFrom] = useState(initialFilters.from)
  const [until, setUntil] = useState(initialFilters.until)
  const [status, setStatus] = useState<TraceSearchFilters['status']>(initialFilters.status)
  const [requestPath, setRequestPath] = useState(initialRequestFilters.path)
  const [requestStatusCode, setRequestStatusCode] = useState(initialRequestFilters.statusCode)
  const [requestMinDuration, setRequestMinDuration] = useState(initialRequestFilters.minDuration)
  const [requestMaxDuration, setRequestMaxDuration] = useState(initialRequestFilters.maxDuration)
  const [selectedEdge, setSelectedEdge] = useState('')
  const [edgeDetails, setEdgeDetails] = useState<EdgeDetails | null>(null)
  const [edgeLoading, setEdgeLoading] = useState(false)
  const [graphZoom, setGraphZoom] = useState(1)
  const [heatMetric, setHeatMetric] = useState<HeatMetric>('calls')
  const [selectedTrace, setSelectedTrace] = useState<TraceDetails | null>(null)
  const [waterfallOpen, setWaterfallOpen] = useState(true)
  const [flamegraphOpen, setFlamegraphOpen] = useState(false)
  const [bookmarkNote, setBookmarkNote] = useState('')
  const [bookmarkBusy, setBookmarkBusy] = useState('')
  const [serviceTiming, setServiceTiming] = useState<TraceServiceTiming | null>(null)
  const [selectedTimingService, setSelectedTimingService] = useState<string | null>(null)
  const [serviceTimingLoading, setServiceTimingLoading] = useState(false)
  const [shareReportOpen, setShareReportOpen] = useState(false)
  const [incidentReportOpen, setIncidentReportOpen] = useState(false)
  const [incidentReport, setIncidentReport] = useState<IncidentReport | null>(null)
  const [incidentReportLoading, setIncidentReportLoading] = useState(false)
  const [incidentReportDownloading, setIncidentReportDownloading] = useState(false)
  const [incidentReportError, setIncidentReportError] = useState('')
  const [hiddenReportFields, setHiddenReportFields] = useState<string[]>(DEFAULT_HIDDEN_REPORT_FIELDS)
  const [shareReportHtml, setShareReportHtml] = useState('')
  const [shareReportLoading, setShareReportLoading] = useState(false)
  const [shareReportError, setShareReportError] = useState('')
  const [importing, setImporting] = useState(false)
  const [imported, setImported] = useState('')
  const [manualRefresh, setManualRefresh] = useState(0)
  const [savingSpan, setSavingSpan] = useState('')
  const [matchingTraces, setMatchingTraces] = useState<MatchingTrace[]>([])
  const [selectedTraceIds, setSelectedTraceIds] = useState<string[]>([])
  const [scopeGraphToSelectedTraces, setScopeGraphToSelectedTraces] = useState(false)
  const [traceCount, setTraceCount] = useState(0)
  const [matchingRequests, setMatchingRequests] = useState<MatchingRequest[]>([])
  const [requestCount, setRequestCount] = useState(0)
  const [traceLoading, setTraceLoading] = useState(true)
  const [savedQueries, setSavedQueries] = useState<SavedQuery[]>([])
  const [queryError, setQueryError] = useState('')
  const [saveName, setSaveName] = useState('')
  const [showSave, setShowSave] = useState(false)
  const [editingQuery, setEditingQuery] = useState('')
  const [editingName, setEditingName] = useState('')
  const [queryBusy, setQueryBusy] = useState(false)
  const [actionMessage, setActionMessage] = useState('')

  const filters: TraceSearchFilters = { service, search, from, until, status }
  const requestFilters: RequestSearchFilters = {
    path: requestPath,
    statusCode: requestStatusCode,
    minDuration: requestMinDuration,
    maxDuration: requestMaxDuration,
  }
  const selectedTiming = serviceTiming?.trace_id === selectedTrace?.trace_id ? serviceTiming : null
  const matchingTiming = selectedTiming?.selected_service === selectedTimingService ? selectedTiming : null
  const serviceMapFilters = serviceMapQuery(from, until, selectedTraceIds, scopeGraphToSelectedTraces)

  useEffect(() => {
    let disposed = false
    api<SavedQuery[]>('/saved-queries').then(result => {
      if (!disposed) setSavedQueries(result)
    }).catch(reason => {
      if (!disposed) setQueryError(reason instanceof Error ? reason.message : String(reason))
    })
    return () => { disposed = true }
  }, [imported, refreshKey])

  useEffect(() => {
    let disposed = false
    if (from && until && Date.parse(from) > Date.parse(until)) {
      setMatchingTraces([])
      setTraceCount(0)
      setMatchingRequests([])
      setRequestCount(0)
      setTraceLoading(false)
      return
    }
    setTraceLoading(true)
    api<TraceSearchResult>(`/traces/search${traceSearchQuery(filters, requestFilters)}`).then(result => {
      if (!disposed) {
        setMatchingTraces(result.traces)
        setTraceCount(result.total)
        setMatchingRequests(result.results || [])
        setRequestCount(result.results_total ?? result.results?.length ?? 0)
      }
    }).catch(reason => {
      if (!disposed) {
        setMatchingTraces([])
        setTraceCount(0)
        setMatchingRequests([])
        setRequestCount(0)
        setQueryError(reason instanceof Error ? reason.message : String(reason))
      }
    }).finally(() => { if (!disposed) setTraceLoading(false) })
    return () => { disposed = true }
  }, [service, search, from, until, status, requestPath, requestStatusCode, requestMinDuration, requestMaxDuration, imported, refreshKey, manualRefresh])

  useEffect(() => {
    let disposed = false
    if (from && until && Date.parse(from) > Date.parse(until)) {
      setError('结束时间不能早于开始时间。')
      setData(null)
      setSelectedEdge('')
      setLoading(false)
      return
    }
    setLoading(true)
    api<ServiceMapData>(`/service-map${serviceMapFilters}`).then(result => {
      if (!disposed) {
        setData(result)
        setError('')
        setSelectedEdge(current => result.edges.some(edge => edge.id === current) ? current : '')
      }
    }).catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setLoading(false) })
    return () => { disposed = true }
  }, [from, until, refreshKey, imported, manualRefresh, serviceMapFilters])

  useEffect(() => {
    let disposed = false
    setEdgeDetails(null)
    if (!selectedEdge || (from && until && Date.parse(from) > Date.parse(until))) {
      setEdgeLoading(false)
      return
    }
    setSelectedTrace(null)
    setEdgeLoading(true)
    api<EdgeDetails>(`/service-map/edges/${encodeURIComponent(selectedEdge)}${serviceMapFilters}`)
      .then(result => { if (!disposed) setEdgeDetails(result) })
      .catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setEdgeLoading(false) })
    return () => { disposed = true }
  }, [selectedEdge, from, until, imported, refreshKey, manualRefresh, serviceMapFilters])

  async function importFile(file?: File) {
    if (!file) return
    setImporting(true)
    setError('')
    setImported('')
    try {
      const result = await importTraceFile<ImportResult>(file)
      setImported(`${result.accepted.toLocaleString('zh-CN')} spans 已导入。`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setImporting(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  async function openTrace(traceId: string) {
    setError('')
    try {
      const detail = await api<TraceDetails>(`/traces/${encodeURIComponent(traceId)}`)
      setSelectedTimingService(null)
      setWaterfallOpen(true)
      setFlamegraphOpen(false)
      setBookmarkNote(detail.bookmark?.note || '')
      setSelectedTrace(detail)
    }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
  }

  async function saveRequestBookmark(traceId: string, note: string) {
    setBookmarkBusy(traceId)
    setError('')
    try {
      const bookmark = await api<RequestBookmark>(`/traces/${encodeURIComponent(traceId)}/bookmark`, { note: note.trim() }, 'PUT')
      setMatchingRequests(current => current.map(request => request.trace_id === traceId
        ? { ...request, bookmarked: true, bookmark_note: bookmark.note }
        : request))
      setSelectedTrace(current => current?.trace_id === traceId ? { ...current, bookmark } : current)
      if (selectedTrace?.trace_id === traceId) setBookmarkNote(bookmark.note)
      onBookmarkChange?.()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBookmarkBusy('')
    }
  }

  async function removeRequestBookmark(traceId: string) {
    setBookmarkBusy(traceId)
    setError('')
    try {
      await api<{ bookmarked: false }>(`/traces/${encodeURIComponent(traceId)}/bookmark`, undefined, 'DELETE')
      setMatchingRequests(current => current.map(request => request.trace_id === traceId
        ? { ...request, bookmarked: false, bookmark_note: '' }
        : request))
      setSelectedTrace(current => current?.trace_id === traceId ? { ...current, bookmark: null } : current)
      if (selectedTrace?.trace_id === traceId) setBookmarkNote('')
      onBookmarkChange?.()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBookmarkBusy('')
    }
  }

  useEffect(() => {
    const traceId = new URLSearchParams(window.location.search).get('trace_id')
    if (traceId) void openTrace(traceId)
  }, [])

  useEffect(() => {
    if (!openTarget) return
    const params = new URLSearchParams(window.location.search)
    params.set('view', 'service_map')
    params.set('trace_id', openTarget.trace_id)
    params.set('span_id', openTarget.span_id)
    window.history.pushState({}, '', `${window.location.pathname}?${params}${window.location.hash}`)
    void openTrace(openTarget.trace_id)
  }, [openTarget?.requestId])

  useEffect(() => {
    if (!selectedTrace) return
    const params = new URLSearchParams(window.location.search)
    if (params.get('trace_id') !== selectedTrace.trace_id) return
    const spanId = params.get('span_id')
    const targetId = spanId ? `trace-span-${spanId}` : 'trace-detail'
    window.requestAnimationFrame?.(() => document.getElementById(targetId)?.scrollIntoView?.({ block: 'center' }))
  }, [selectedTrace?.trace_id, openTarget?.requestId])

  useEffect(() => {
    if (!selectedTrace) {
      setServiceTiming(null)
      setServiceTimingLoading(false)
      return
    }
    let disposed = false
    const query = new URLSearchParams()
    if (selectedTimingService) query.set('service', selectedTimingService)
    const queryString = query.toString()
    const suffix = queryString ? `?${queryString}` : ''
    setServiceTimingLoading(true)
    api<TraceServiceTiming>(`/traces/${encodeURIComponent(selectedTrace.trace_id)}/service-timing${suffix}`)
      .then(result => { if (!disposed) setServiceTiming(result) })
      .catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setServiceTimingLoading(false) })
    return () => { disposed = true }
  }, [selectedTrace?.trace_id, selectedTimingService])

  useEffect(() => {
    if (!selectedTimingService || serviceTimingLoading || !matchingTiming?.requests.length) return
    const firstRequest = matchingTiming.requests[0]
    const requestElement = document.getElementById(`trace-span-${firstRequest.span_id}`)
    requestElement?.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
  }, [matchingTiming, selectedTimingService, serviceTimingLoading])

  useEffect(() => {
    if (!selectedTrace || !shareReportOpen) return
    const controller = new AbortController()
    const query = new URLSearchParams({ hidden_fields: hiddenReportFields.join(',') })
    const token = sessionStorage.getItem(TOKEN_KEY)
    setShareReportHtml('')
    setShareReportError('')
    setShareReportLoading(true)
    fetch(`/api/traces/${encodeURIComponent(selectedTrace.trace_id)}/share-report?${query}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      signal: controller.signal,
      cache: 'no-store',
    }).then(async response => {
      if (!response.ok) {
        const detail = await response.json().catch(() => null)
        throw new Error(typeof detail?.detail === 'string' ? detail.detail : `报告生成失败（HTTP ${response.status}）`)
      }
      return response.text()
    }).then(html => setShareReportHtml(html)).catch(reason => {
      if (!controller.signal.aborted) setShareReportError(reason instanceof Error ? reason.message : String(reason))
    }).finally(() => {
      if (!controller.signal.aborted) setShareReportLoading(false)
    })
    return () => controller.abort()
  }, [selectedTrace?.trace_id, shareReportOpen, hiddenReportFields])

  useEffect(() => {
    if (!selectedTrace || !incidentReportOpen) return
    let disposed = false
    setIncidentReport(null)
    setIncidentReportError('')
    setIncidentReportLoading(true)
    api<IncidentReport>(`/traces/${encodeURIComponent(selectedTrace.trace_id)}/incident-report?format=json`)
      .then(report => { if (!disposed) setIncidentReport(report) })
      .catch(reason => { if (!disposed) setIncidentReportError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setIncidentReportLoading(false) })
    return () => { disposed = true }
  }, [selectedTrace?.trace_id, incidentReportOpen])

  function openRequest(spanId: string) {
    if (selectedTimingService && (serviceTimingLoading || !matchingTiming?.requests.some(span => span.span_id === spanId))) {
      setSelectedTimingService(null)
    }
    window.requestAnimationFrame(() => {
      const request = document.getElementById(`trace-span-${spanId}`)
      request?.focus({ preventScroll: true })
      request?.scrollIntoView?.({ block: 'center' })
    })
  }

  function updateSpan(spanId: string, changes: Partial<ServiceTraceSpan>) {
    setSelectedTrace(current => current && ({ ...current, spans: current.spans.map(span => span.span_id === spanId ? { ...span, ...changes } : span) }))
    setServiceTiming(current => current && ({
      ...current,
      requests: current.requests.map(span => span.span_id === spanId ? { ...span, ...changes } : span),
    }))
  }

  async function toggleBookmark(span: ServiceTraceSpan) {
    const bookmarked = !span.bookmarked
    const annotation = { bookmarked, labels: span.labels || [], note: span.note || '', severity: span.severity || 'medium' as InvestigationSeverity }
    updateSpan(span.span_id, annotation)
    try {
      const saved = await api<Partial<ServiceTraceSpan>>(`/traces/${encodeURIComponent(span.trace_id)}/spans/${encodeURIComponent(span.span_id)}/annotation`, annotation, 'PUT')
      updateSpan(span.span_id, { ...annotation, ...saved })
      onBookmarkChange?.()
    } catch (reason) {
      updateSpan(span.span_id, { bookmarked: span.bookmarked })
      setError(reason instanceof Error ? reason.message : String(reason))
    }
  }

  async function saveAnnotation(span: ServiceTraceSpan) {
    const annotation = { bookmarked: span.bookmarked || false, labels: span.labels || [], note: span.note || '', severity: span.severity || 'medium' as InvestigationSeverity }
    const key = `${span.trace_id}/${span.span_id}`
    setSavingSpan(key)
    try {
      const saved = await api<Partial<ServiceTraceSpan>>(`/traces/${encodeURIComponent(span.trace_id)}/spans/${encodeURIComponent(span.span_id)}/annotation`, annotation, 'PUT')
      updateSpan(span.span_id, { ...annotation, ...saved })
      onBookmarkChange?.()
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally { setSavingSpan('') }
  }

  function toggleCallSpans(call: ServiceCall) {
    const spans = call.span_ids.map(span_id => ({ trace_id: call.trace_id, span_id }))
    const allSelected = spans.length > 0 && spans.every(span => selectedSpanIds.some(item =>
      item.trace_id === span.trace_id && item.span_id === span.span_id))
    spans.filter(span => selectedSpanIds.some(item => item.trace_id === span.trace_id && item.span_id === span.span_id) === allSelected)
      .forEach(span => onToggleSpan?.(span))
  }

  async function refreshSavedQueries() {
    const result = await api<SavedQuery[]>('/saved-queries')
    setSavedQueries(result)
  }

  async function saveQuery(event: FormEvent) {
    event.preventDefault()
    if (!saveName.trim()) return
    setQueryBusy(true)
    setQueryError('')
    try {
      await api<SavedQuery>('/saved-queries', { name: saveName.trim(), filters: { ...filters, from: utcDateTime(from), until: utcDateTime(until) } })
      await refreshSavedQueries()
      setShowSave(false)
      setSaveName('')
    } catch (reason) {
      setQueryError(reason instanceof Error ? reason.message : String(reason))
    } finally { setQueryBusy(false) }
  }

  async function renameQuery(event: FormEvent, queryId: string) {
    event.preventDefault()
    if (!editingName.trim()) return
    setQueryBusy(true)
    setQueryError('')
    try {
      await api<SavedQuery>(`/saved-queries/${encodeURIComponent(queryId)}`, { name: editingName.trim() }, 'PATCH')
      await refreshSavedQueries()
      setEditingQuery('')
      setEditingName('')
    } catch (reason) {
      setQueryError(reason instanceof Error ? reason.message : String(reason))
    } finally { setQueryBusy(false) }
  }

  async function removeQuery(queryId: string) {
    setQueryBusy(true)
    setQueryError('')
    try {
      await api(`/saved-queries/${encodeURIComponent(queryId)}`, undefined, 'DELETE')
      setSavedQueries(current => current.filter(query => query.id !== queryId))
    } catch (reason) {
      setQueryError(reason instanceof Error ? reason.message : String(reason))
    } finally { setQueryBusy(false) }
  }

  function openQuery(query: SavedQuery) {
    setService(query.filters.service || '')
    setSearch(query.filters.search || '')
    setFrom(localDateTime(query.filters.from || ''))
    setUntil(localDateTime(query.filters.until || ''))
    setStatus(query.filters.status || '')
    setSelectedEdge('')
    setSelectedTrace(null)
  }

  async function copyShareUrl() {
    try {
      await navigator.clipboard.writeText(shareUrl(filters, requestFilters))
      setActionMessage('分享链接已复制。')
    } catch {
      setActionMessage('无法访问剪贴板，请检查浏览器权限后重试。')
    }
  }

  function exportMatches(format: 'json' | 'csv') {
    const content = format === 'json'
      ? JSON.stringify({ filters: { ...filters, from: utcDateTime(from), until: utcDateTime(until) }, total: traceCount, traces: matchingTraces }, null, 2)
      : [
          ['trace_id', 'span_count', 'services', 'started_at'],
          ...matchingTraces.map(trace => [trace.trace_id, String(trace.span_count), trace.services.join('|'), trace.started_at]),
        ].map(row => row.map(value => `"${value.replaceAll('"', '""')}"`).join(',')).join('\r\n')
    const blob = new Blob([content], { type: format === 'json' ? 'application/json;charset=utf-8' : 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `traceforge-traces-${new Date().toISOString().slice(0, 10)}.${format}`
    document.body.append(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    setActionMessage(`已导出 ${matchingTraces.length.toLocaleString('zh-CN')} 条 trace（${format.toUpperCase()}）。`)
  }

  function exportShareReport() {
    if (!shareReportHtml || !selectedTrace) return
    const url = URL.createObjectURL(new Blob([shareReportHtml], { type: 'text/html;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `traceforge-report-${selectedTrace.trace_id}.html`
    document.body.append(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  async function exportIncidentReport() {
    if (!selectedTrace || !incidentReport) return
    setIncidentReportDownloading(true)
    setIncidentReportError('')
    try {
      await downloadTraceIncidentReport(selectedTrace.trace_id)
    } catch (reason) {
      setIncidentReportError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setIncidentReportDownloading(false)
    }
  }

  function toggleHiddenReportField(field: string) {
    setHiddenReportFields(current => current.includes(field)
      ? current.filter(item => item !== field)
      : [...current, field])
  }

  const query = search.trim().toLowerCase()
  const exactService = service.trim().toLowerCase()
  const edges = (data?.edges || [])
    .filter(edge => (!query || `${edge.source} ${edge.target}`.toLowerCase().includes(query)) && (!exactService || edge.source.toLowerCase() === exactService || edge.target.toLowerCase() === exactService))
    .sort((left, right) => heatValue(right, heatMetric) - heatValue(left, heatMetric) || left.source.localeCompare(right.source) || left.target.localeCompare(right.target))
  const maxHeat = Math.max(0, ...edges.map(edge => heatValue(edge, heatMetric)))
  const matchingServices = (data?.nodes || []).filter(node => (!query || node.service.toLowerCase().includes(query)) && (!exactService || node.service.toLowerCase() === exactService))
  const serviceNames = [...new Set([...matchingServices.map(node => node.service), ...edges.flatMap(edge => [edge.source, edge.target])])]
  const points = new Map(serviceNames.map((service, index) => [service, point(index, serviceNames.length)]))
  const nodes = (data?.nodes || []).filter(node => serviceNames.includes(node.service))
  const incidentEntryDuration = incidentReport?.duration_us == null ? null : incidentReport.duration_us / 1000

  useEffect(() => {
    if (selectedEdge && !edges.some(edge => edge.id === selectedEdge)) {
      setSelectedEdge('')
      setEdgeDetails(null)
      setSelectedTrace(null)
    }
  }, [selectedEdge, edges])

  return <section className="service-map-page">
    <div className="service-map-toolbar">
      <label className="search-field"><Search size={15}/><input aria-label="搜索服务" placeholder="搜索服务名称…" value={search} onChange={event => setSearch(event.target.value)}/></label>
      <label className="service-map-date"><span>开始时间</span><input aria-label="开始时间" type="datetime-local" value={from} onChange={event => setFrom(event.target.value)}/></label>
      <label className="service-map-date"><span>结束时间</span><input aria-label="结束时间" type="datetime-local" value={until} onChange={event => setUntil(event.target.value)}/></label>
      <label className="service-map-date"><span>Trace 状态</span><select aria-label="Trace 状态" value={status} onChange={event => setStatus(event.target.value as TraceSearchFilters['status'])}><option value="">全部状态</option><option value="error">错误</option><option value="ok">正常</option></select></label>
      <input ref={fileInput} className="service-map-file" type="file" accept="application/json,.json" aria-label="选择 OTLP JSON 文件" onChange={event => void importFile(event.target.files?.[0])}/>
      <button className="button primary" onClick={() => fileInput.current?.click()} disabled={importing}>
        {importing ? <LoaderCircle size={15} className="spin"/> : <FileJson2 size={15}/>}导入 OTLP JSON
      </button>
    </div>
    {error && <div className="service-map-error" role="alert"><AlertCircle size={15}/>{error}</div>}
    {queryError && <div className="service-map-error" role="alert"><AlertCircle size={15}/>{queryError}<button className="link-button" onClick={() => setQueryError('')}>关闭</button></div>}
    {imported && <div className="service-map-success">{imported}</div>}
    <section className="request-search-panel" aria-label="请求搜索">
      <div className="request-search-heading"><div><h2>请求搜索</h2><span>{traceLoading ? '正在筛选请求…' : `${requestCount.toLocaleString('zh-CN')} 条请求`}</span></div></div>
      <div className="request-search-form">
        <label><span>接口路径关键词</span><input aria-label="接口路径关键词" value={requestPath} onChange={event => setRequestPath(event.target.value)} placeholder="例如：/api/orders"/></label>
        <label><span>入口服务</span><input aria-label="入口服务" value={service} onChange={event => setService(event.target.value)} placeholder="例如：checkout"/></label>
        <label><span>HTTP 状态码</span><input aria-label="HTTP 状态码" value={requestStatusCode} onChange={event => setRequestStatusCode(event.target.value)} placeholder="例如：500 或 5xx"/></label>
        <label><span>最短耗时（ms）</span><input aria-label="最短耗时（ms）" type="number" min="0" step="any" value={requestMinDuration} onChange={event => setRequestMinDuration(event.target.value)} placeholder="不限"/></label>
        <label><span>最长耗时（ms）</span><input aria-label="最长耗时（ms）" type="number" min="0" step="any" value={requestMaxDuration} onChange={event => setRequestMaxDuration(event.target.value)} placeholder="不限"/></label>
      </div>
      <div className="request-search-shortcuts" aria-label="常用请求筛选">
        <button type="button" className={requestStatusCode.trim() === '5xx' ? 'active' : ''} aria-pressed={requestStatusCode.trim() === '5xx'} onClick={() => setRequestStatusCode(current => current.trim() === '5xx' ? '' : '5xx')}>5xx 请求</button>
        <button type="button" className={requestMinDuration === '1000' && !requestMaxDuration ? 'active' : ''} aria-pressed={requestMinDuration === '1000' && !requestMaxDuration} onClick={() => {
          if (requestMinDuration === '1000' && !requestMaxDuration) setRequestMinDuration('')
          else { setRequestMinDuration('1000'); setRequestMaxDuration('') }
        }}>超过 1 秒</button>
        <button type="button" className="request-search-reset" onClick={() => {
          setRequestPath('')
          setRequestStatusCode('')
          setRequestMinDuration('')
          setRequestMaxDuration('')
          setService('')
        }}>清除条件</button>
      </div>
      <div className="request-search-results">
        {traceLoading ? <div className="request-search-empty"><LoaderCircle size={15} className="spin"/>正在搜索请求…</div>
          : matchingRequests.length ? matchingRequests.map(request => {
            const statusClass = request.http_status_code === null ? 'unknown' : request.http_status_code >= 500 ? 'error' : request.http_status_code >= 400 ? 'warning' : 'ok'
            return <article className="request-search-result" key={request.trace_id}>
              <div className="request-search-result-main">
                <time dateTime={request.started_at}>{new Date(request.started_at).toLocaleString('zh-CN')}</time>
                <strong title={request.path || ''}>{request.path || '未记录接口路径'}</strong>
                <div className="request-search-result-meta">
                  <span className={`request-status-code ${statusClass}`}>{request.http_status_code ?? '—'}</span>
                  <span>{formatDuration(request.duration_ms)}</span>
                  <span>入口服务：{request.entry_service}</span>
                </div>
                <code>Trace ID：{request.trace_id}</code>
                <div className="request-bookmark-controls">
                  <label><span>{request.bookmarked ? '收藏备注' : '备注（可选）'}</span><input aria-label={`Trace ${request.trace_id} 收藏备注`} maxLength={240} value={request.bookmark_note || ''} onChange={event => setMatchingRequests(current => current.map(item => item.trace_id === request.trace_id ? { ...item, bookmark_note: event.target.value } : item))} placeholder="写一句关注原因"/></label>
                  <button className="button secondary small" disabled={bookmarkBusy === request.trace_id} onClick={() => void saveRequestBookmark(request.trace_id, request.bookmark_note || '')}>{bookmarkBusy === request.trace_id ? <LoaderCircle size={12} className="spin"/> : <Bookmark size={12}/>} {request.bookmarked ? '更新收藏' : '收藏请求'}</button>
                  {request.bookmarked && <button className="link-button" disabled={bookmarkBusy === request.trace_id} onClick={() => void removeRequestBookmark(request.trace_id)}>取消收藏</button>}
                </div>
              </div>
              <button className="link-button" onClick={() => void openTrace(request.trace_id)}>查看时间线 <ArrowRight size={12}/></button>
            </article>
          }) : <p className="request-search-empty">{requestCount ? '没有可显示的请求。' : '当前条件没有匹配请求。'}</p>}
      </div>
    </section>
    <section className="saved-query-panel" aria-label="已保存的查询">
      <div className="saved-query-heading"><div><h2>已保存的查询</h2><span>保存当前服务与时间筛选，随时恢复结果。</span></div><button className="button secondary small" onClick={() => setShowSave(value => !value)}><Plus size={13}/>{showSave ? '取消' : '保存当前查询'}</button></div>
      {showSave && <form className="saved-query-save" onSubmit={event => void saveQuery(event)}><label><span>查询名称</span><input autoFocus aria-label="查询名称" maxLength={80} value={saveName} onChange={event => setSaveName(event.target.value)} placeholder="例如：结算服务近一小时错误"/></label><button className="button primary small" type="submit" disabled={queryBusy || !saveName.trim()}>{queryBusy ? <LoaderCircle size={13} className="spin"/> : <Check size={13}/>}保存</button></form>}
      {savedQueries.length ? <div className="saved-query-list">{savedQueries.map(query => <article className="saved-query-item" key={query.id}>
        {editingQuery === query.id ? <form className="saved-query-rename" onSubmit={event => void renameQuery(event, query.id)}><input aria-label={`重命名 ${query.name}`} maxLength={80} value={editingName} onChange={event => setEditingName(event.target.value)} autoFocus/><button aria-label="确认重命名" className="icon-button" disabled={queryBusy || !editingName.trim()}><Check size={14}/></button><button type="button" aria-label="取消重命名" className="icon-button" onClick={() => setEditingQuery('')}><X size={14}/></button></form> : <button className="saved-query-open" onClick={() => openQuery(query)}><strong>{query.name}</strong><span>{query.result_count.toLocaleString('zh-CN')} 条匹配 trace · {[query.filters.service, query.filters.search].filter(Boolean).join(' / ') || '所有服务'}{query.filters.status ? ` · ${query.filters.status === 'error' ? '错误' : '正常'}` : ''}{query.filters.from || query.filters.until ? ' · 时间范围' : ''}</span></button>}
        {editingQuery !== query.id && <div className="saved-query-actions"><button className="link-button saved-query-apply" aria-label={`应用查询 ${query.name}`} disabled={queryBusy} onClick={() => openQuery(query)}>应用查询</button><button className="icon-button" aria-label={`重命名 ${query.name}`} title="重命名" disabled={queryBusy} onClick={() => { setEditingQuery(query.id); setEditingName(query.name) }}><Pencil size={13}/></button><button className="icon-button" aria-label={`删除 ${query.name}`} title="删除" disabled={queryBusy} onClick={() => void removeQuery(query.id)}><Trash2 size={13}/></button></div>}
      </article>)}</div> : <p className="saved-query-empty">尚未保存查询。调整上方筛选条件后即可保存。</p>}
    </section>
    <section className="trace-search-results" aria-label="匹配的 trace">
      <div className="trace-search-heading"><div><h2>匹配的 traces</h2><span>{traceLoading ? '正在查询…' : `${traceCount.toLocaleString('zh-CN')} 条结果`}</span></div><div className="trace-search-actions"><span>{selectedTraceIds.length}/100 已选</span>{selectedTraceIds.length > 0 && <button className="link-button" onClick={() => { setSelectedTraceIds([]); setScopeGraphToSelectedTraces(false) }}>清空所选</button>}<button className="link-button" onClick={() => void copyShareUrl()}><Share2 size={12}/>复制分享链接</button><button className="link-button" onClick={() => exportMatches('csv')} disabled={traceLoading || !matchingTraces.length}>导出 CSV</button><button className="link-button" onClick={() => exportMatches('json')} disabled={traceLoading || !matchingTraces.length}><FileJson2 size={12}/>导出 JSON</button></div></div>
      {actionMessage && <p className="trace-search-action-message" role="status">{actionMessage}</p>}
      {traceLoading ? <div className="trace-search-empty"><LoaderCircle size={16} className="spin"/>正在搜索导入的 traces…</div>
        : matchingTraces.length ? <div className="trace-search-list">{matchingTraces.map(trace => <article className="trace-search-item" key={trace.trace_id}><input className="trace-select" type="checkbox" aria-label={`选择 Trace ${trace.trace_id}`} checked={selectedTraceIds.includes(trace.trace_id)} disabled={!selectedTraceIds.includes(trace.trace_id) && selectedTraceIds.length >= 100} onChange={() => {
          if (selectedTraceIds.includes(trace.trace_id)) {
            setSelectedTraceIds(selectedTraceIds.filter(traceId => traceId !== trace.trace_id))
            if (selectedTraceIds.length === 1) setScopeGraphToSelectedTraces(false)
          } else if (selectedTraceIds.length < 100) {
            setSelectedTraceIds([...selectedTraceIds, trace.trace_id])
          }
        }}/><div><code>{trace.trace_id}</code><span>{trace.span_count} spans{trace.services.length ? ` · ${trace.services.join(', ')}` : ''}</span><div><a className="link-button" href={traceCompareUrl('baseline_trace_id', trace.trace_id)} aria-label={`将 Trace ${trace.trace_id} 设为基线`}>设为基线</a><a className="link-button" href={traceCompareUrl('current_trace_id', trace.trace_id)} aria-label={`将 Trace ${trace.trace_id} 设为当前`}>设为当前</a></div></div><time>{new Date(trace.started_at).toLocaleString('zh-CN')}</time><button className="link-button" onClick={() => void openTrace(trace.trace_id)}>打开 <ArrowRight size={12}/></button></article>)}</div>
          : <p className="trace-search-empty">{traceCount ? '没有可显示的结果。' : '当前筛选没有匹配 trace。'}</p>}
    </section>
    <div className="service-map-layout">
      <section className="service-map-graph" aria-label="服务调用图">
        <div className="service-map-graph-heading">
          <div><h2>服务调用</h2><span>{data?.span_count.toLocaleString('zh-CN') || 0} spans · {edges.length} 条关系</span></div>
          <div className="service-map-graph-actions">
            <label className="service-map-trace-scope">
              <input type="checkbox" aria-label="仅显示所选 traces" checked={scopeGraphToSelectedTraces} disabled={selectedTraceIds.length === 0} onChange={event => setScopeGraphToSelectedTraces(event.target.checked)}/>
              仅显示所选 traces
            </label>
            <label className="service-map-date">
              <span>关系热度</span>
              <select aria-label="关系热度" value={heatMetric} onChange={event => setHeatMetric(event.target.value as HeatMetric)}>
                <option value="calls">调用次数</option>
                <option value="total_duration">总耗时</option>
                <option value="average_duration">平均耗时</option>
              </select>
            </label>
            <button className="icon-button" title="缩小服务图" aria-label="缩小服务图" disabled={graphZoom <= 0.5} onClick={() => setGraphZoom(value => Math.max(0.5, Math.round((value - 0.25) * 100) / 100))}><ZoomOut size={15}/></button>
            <button className="icon-button" title="放大服务图" aria-label="放大服务图" disabled={graphZoom >= 3} onClick={() => setGraphZoom(value => Math.min(3, Math.round((value + 0.25) * 100) / 100))}><ZoomIn size={15}/></button>
            <button className="icon-button" title="重置服务图缩放" aria-label="重置服务图缩放" disabled={graphZoom === 1} onClick={() => setGraphZoom(1)}><RotateCcw size={14}/></button>
            <button className="icon-button" title="刷新服务图" aria-label="刷新服务图" onClick={() => setManualRefresh(value => value + 1)}><Share2 size={16}/></button>
          </div>
        </div>
        {loading ? <div className="service-map-empty"><LoaderCircle className="spin" size={20}/>正在读取导入的 spans…</div>
          : !edges.length && !nodes.length ? <div className="service-map-empty"><Share2 size={24}/><strong>{data?.span_count ? '没有匹配的服务或调用关系' : '导入 trace 后查看调用关系'}</strong><span>{data?.span_count ? '调整服务搜索或时间范围。' : '选择 OTLP JSON 导出文件，或将本地服务 trace 导入此视图。'}</span></div>
            : <svg className="service-map-svg" viewBox="0 0 780 440" role="img" aria-label="可点击的服务调用关系图">
              <defs><marker id="service-map-arrow" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="context-stroke"/></marker></defs>
              <g transform={`translate(${390 * (1 - graphZoom)} ${220 * (1 - graphZoom)}) scale(${graphZoom})`}>
              {edges.map((edge, index) => {
                const source = points.get(edge.source), target = points.get(edge.target)
                if (!source || !target) return null
                const bend = (index - (edges.length - 1) / 2) * 26
                const control = { x: (source.x + target.x) / 2, y: (source.y + target.y) / 2 + bend }
                const startLength = Math.hypot(control.x - source.x, control.y - source.y) || 1
                const endLength = Math.hypot(target.x - control.x, target.y - control.y) || 1
                const start = { x: source.x + ((control.x - source.x) * 81) / startLength,
                  y: source.y + ((control.y - source.y) * 29) / startLength }
                const end = { x: target.x - ((target.x - control.x) * 83) / endLength,
                  y: target.y - ((target.y - control.y) * 29) / endLength }
                const path = `M ${start.x} ${start.y} Q ${control.x} ${control.y} ${end.x} ${end.y}`
                return <g key={edge.id} className={`service-map-edge ${edge.errors ? 'has-errors' : ''} ${edge.relation === 'missing_parent' ? 'unknown-edge' : ''} ${selectedEdge === edge.id ? 'selected' : ''}`}
                  role="button" tabIndex={0} aria-label={`${edge.source} 到 ${edge.target}，${edge.calls} 次调用，${edge.errors} 次错误`}
                  aria-pressed={selectedEdge === edge.id}
                  onClick={() => setSelectedEdge(edge.id)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelectedEdge(edge.id) } }}>
                  <path className="service-map-hit" d={path}/><path className="service-map-line" d={path} markerEnd="url(#service-map-arrow)" style={{ strokeWidth: 2 + (maxHeat ? 5 * heatValue(edge, heatMetric) / maxHeat : 0) }}/>
                  <text x={control.x} y={control.y - 7} textAnchor="middle" className="service-map-edge-label">{edge.calls} 次调用 · {edge.errors} 次错误{heatMetric !== 'calls' ? ` · ${formatDuration(heatMetric === 'total_duration' ? totalDuration(edge) : edge.client_duration_ms.average)}` : ''}</text>
                </g>
              })}
              {nodes.map(node => {
                const at = points.get(node.service)
                return at && <g key={node.id} className={`service-map-node ${node.service === 'Unknown parent' ? 'unknown-node' : ''}`} transform={`translate(${at.x} ${at.y})`}>
                  <rect x="-80" y="-27" width="160" height="54" rx="12"/>
                  <text y="-2" textAnchor="middle">{node.service.length > 19 ? `${node.service.slice(0, 18)}…` : node.service}</text>
                  <text y="15" textAnchor="middle" className="service-map-node-count">{node.spans} spans</text>
                </g>
              })}
              </g>
            </svg>}
        <div className="service-map-legend"><span><i className="legend-observed"/>已观测的跨服务调用</span><span><i className="legend-unknown"/>父 span 缺失</span><span>线条越粗，所选热度越高</span><span>耗时来自客户端 span</span></div>
        {!loading && edges.length > 0 && <div className="service-map-heat-table">
          <table aria-label="调用关系热度">
            <thead><tr>
              <th scope="col">调用关系</th><th scope="col">调用次数</th><th scope="col">错误数</th><th scope="col">总耗时</th><th scope="col">平均耗时</th>
            </tr></thead>
            <tbody>{edges.map(edge => <tr key={edge.id} className={selectedEdge === edge.id ? 'selected' : ''}>
              <td><button
                className="link-button"
                aria-label={`查看 ${edge.source} → ${edge.target} 的关联链路`}
                aria-pressed={selectedEdge === edge.id}
                onClick={() => setSelectedEdge(edge.id)}
              >{edge.source} → {edge.target}</button></td>
              <td>{edge.calls.toLocaleString('zh-CN')}</td>
              <td className={edge.errors ? 'service-map-table-errors' : ''}>{edge.errors.toLocaleString('zh-CN')}</td>
              <td>{formatDuration(totalDuration(edge))}</td>
              <td>{formatDuration(edge.client_duration_ms.average)}</td>
            </tr>)}</tbody>
          </table>
        </div>}
      </section>
      <aside className="service-map-details" aria-live="polite">
        {edgeLoading ? <div className="service-map-empty"><LoaderCircle size={20} className="spin"/>正在读取关联链路…</div> : !edgeDetails && !selectedTrace ? <div className="service-map-empty"><ArrowRight size={19}/><strong>选择一条连接</strong><span>查看调用次数、错误数和对应的 trace。</span></div> : edgeDetails ? <>
          <div className="service-map-detail-heading"><span className="eyebrow">{edgeDetails.edge.relation === 'missing_parent' ? '父 span 缺失' : '已观测的服务关系'}</span><h2>{edgeDetails.edge.source}<ArrowRight size={16}/>{edgeDetails.edge.target}</h2><div className="service-map-stats"><span><strong>{edgeDetails.edge.calls}</strong> 次调用</span><span className="service-map-error-count"><strong>{edgeDetails.edge.errors}</strong> 次错误</span><span><strong>{edgeDetails.edge.trace_count}</strong> 条 trace</span></div></div>
          <div className="service-map-duration"><Clock3 size={14}/><div><strong>客户端调用耗时</strong><span>{edgeDetails.edge.client_duration_ms.count ? `总计 ${formatDuration(totalDuration(edgeDetails.edge))} · 平均 ${formatDuration(edgeDetails.edge.client_duration_ms.average)} · 范围 ${formatDuration(edgeDetails.edge.client_duration_ms.min)}–${formatDuration(edgeDetails.edge.client_duration_ms.max)}` : '未记录客户端 span 耗时'}</span></div></div>
          <div className="service-map-call-list">{edgeDetails.calls.map(call => <article className={`service-map-call ${call.error ? 'call-error' : ''}`} key={`${call.trace_id}-${call.span_id}`}>
            <label className="service-map-call-select"><input type="checkbox" aria-label={`选择调用 spans ${call.name || call.span_id}`} checked={call.span_ids.length > 0 && call.span_ids.every(spanId => selectedSpanIds.some(item => item.trace_id === call.trace_id && item.span_id === spanId))} onChange={() => toggleCallSpans(call)}/><span>选择本次调用的 {call.span_ids.length} 个 spans</span></label>
            <div><span className={call.error ? 'call-status-error' : 'call-status-ok'}>{call.error ? '错误' : '正常'}</span><time>{new Date(call.started_at).toLocaleString('zh-CN')}</time></div>
            <strong>{call.name || 'Span'}</strong>
            {call.duration_ms !== null && <span className="service-map-call-duration">客户端 span · {formatDuration(call.duration_ms)}</span>}
            <code>{call.trace_id.slice(0, 16)}…</code>
            <button className="link-button" onClick={() => void openTrace(call.trace_id)}>查看实际 spans <ArrowRight size={12}/></button>
            <div><a className="link-button" href={traceCompareUrl('baseline_trace_id', call.trace_id)}>设为基线</a><a className="link-button" href={traceCompareUrl('current_trace_id', call.trace_id)}>设为当前</a></div>
          </article>)}</div>
        </> : null}
        {selectedTrace && <section id="trace-detail" className="service-map-trace-detail"><div><span className="eyebrow">链路详情</span><button className="link-button" onClick={() => setSelectedTrace(null)}>关闭</button></div><h3>{selectedTrace.trace_id}</h3><div className="trace-detail-actions"><a className="link-button" href={traceCompareUrl('baseline_trace_id', selectedTrace.trace_id)}>设为基线</a><a className="link-button" href={traceCompareUrl('current_trace_id', selectedTrace.trace_id)}>设为当前</a><button className="button secondary small" aria-expanded={flamegraphOpen} onClick={() => setFlamegraphOpen(current => !current)}><ZoomIn size={12}/>{flamegraphOpen ? '关闭火焰图' : '打开火焰图'}</button><button className="button secondary small" aria-expanded={incidentReportOpen} onClick={() => setIncidentReportOpen(current => !current)}><FileJson2 size={12}/>{incidentReportOpen ? '关闭故障报告' : '生成故障报告'}</button><button className="button secondary small" aria-expanded={shareReportOpen} onClick={() => setShareReportOpen(current => !current)}><Share2 size={12}/>{shareReportOpen ? '关闭分享报告' : '生成分享报告'}</button></div>
        <div className="trace-request-bookmark"><label htmlFor="trace-request-bookmark-note">请求收藏备注</label><textarea id="trace-request-bookmark-note" rows={2} maxLength={240} value={bookmarkNote} onChange={event => setBookmarkNote(event.target.value)} placeholder="写一句需要持续关注的原因"/><div><button className="button secondary small" disabled={bookmarkBusy === selectedTrace.trace_id} onClick={() => void saveRequestBookmark(selectedTrace.trace_id, bookmarkNote)}>{bookmarkBusy === selectedTrace.trace_id ? <LoaderCircle size={12} className="spin"/> : <Bookmark size={12}/>} {selectedTrace.bookmark ? '更新收藏' : '收藏请求'}</button>{selectedTrace.bookmark && <button className="link-button" disabled={bookmarkBusy === selectedTrace.trace_id} onClick={() => void removeRequestBookmark(selectedTrace.trace_id)}>取消收藏</button>}</div></div>
        <button type="button" className="button secondary small" aria-expanded={waterfallOpen} onClick={() => setWaterfallOpen(open => !open)}>{waterfallOpen ? '收起瀑布图' : '打开瀑布图'}</button>
        {waterfallOpen && <TraceWaterfall
          key={selectedTrace.trace_id}
          traceId={selectedTrace.trace_id}
          spans={selectedTrace.spans}
          waterfall={selectedTrace.waterfall}
          title="链路时间线"
          savingSpan={savingSpan}
          onToggleBookmark={toggleBookmark}
          onNoteChange={(spanId, note) => updateSpan(spanId, { note })}
          onSaveAnnotation={saveAnnotation}
          onOpenRequest={openRequest}
        />}
        {incidentReportOpen && <section className="incident-report-panel" aria-label="故障分析报告">
          <div className="incident-report-heading"><strong>故障分析报告</strong><button className="button primary small" disabled={!incidentReport || incidentReportLoading || incidentReportDownloading} onClick={() => void exportIncidentReport()}>{incidentReportDownloading ? '正在下载…' : '下载 Markdown'}</button></div>
          {incidentReportError && <p className="incident-report-error-message" role="alert">{incidentReportError}</p>}
          {incidentReportLoading ? <p className="incident-report-status">正在读取请求链路并生成报告预览…</p> : incidentReport && <>
            <p className="incident-report-summary">{incidentReport.summary}</p>
            <div className="incident-report-metrics"><span><strong>{incidentReport.span_count}</strong> 个调用</span><span className={incidentReport.error_count ? 'has-error' : ''}><strong>{incidentReport.error_count}</strong> 个异常</span><span><strong>{incidentReport.slow_count}</strong> 个慢调用</span><span><strong>{formatDuration(incidentEntryDuration)}</strong> 入口耗时</span></div>
            <dl className="incident-report-request"><div><dt>请求</dt><dd>{[incidentReport.request?.method, incidentReport.request?.path || incidentReport.request?.name].filter(Boolean).join(' ') || incidentReport.timeline[0]?.name || '未记录请求信息'}</dd></div><div><dt>服务</dt><dd>{incidentReport.request?.service || incidentReport.timeline[0]?.component || '—'}</dd></div><div><dt>状态</dt><dd>{incidentReport.request?.status_code ?? incidentReport.request?.status ?? (incidentReport.outcome_recorded ? incidentReport.outcome : '未记录')}</dd></div><div><dt>Trace</dt><dd>{incidentReport.trace_ids.join('、') || selectedTrace.trace_id}</dd></div></dl>
            {incidentReport.diagnostics.length > 0 && <div className="incident-report-diagnostics"><strong>异常信息</strong><ul>{incidentReport.diagnostics.map((message, index) => <li key={`diagnostic-${index}`}>{message}</li>)}</ul></div>}
            <div className="incident-report-timeline-heading"><strong>链路时间线</strong><span>慢调用阈值 {formatDuration(incidentReport.slow_ms)}</span></div>
            <IncidentTimeline nodes={incidentReport.timeline}/>
          </>}
        </section>}
        {shareReportOpen && <section className="share-report-panel" aria-label="分享报告">
          <div className="share-report-heading"><strong>隐藏敏感字段</strong><button className="button primary small" disabled={!shareReportHtml || shareReportLoading} onClick={exportShareReport}>导出 HTML</button></div>
          <div className="share-report-fields">{SHARE_REPORT_FIELDS.map(field => <label key={field.key}><input type="checkbox" checked={hiddenReportFields.includes(field.key)} onChange={() => toggleHiddenReportField(field.key)}/>{field.label}</label>)}</div>
          {shareReportError && <p className="share-report-error" role="alert">{shareReportError}</p>}
          {shareReportLoading ? <p className="share-report-status">正在生成报告预览…</p> : shareReportHtml ? <iframe className="share-report-preview" title="HTML 排查报告预览" sandbox="" srcDoc={shareReportHtml}/> : null}
        </section>}
        {selectedTiming && <ServiceTimingSummary
          services={selectedTiming.services}
          selectedService={selectedTimingService}
          onSelectService={setSelectedTimingService}
          loading={serviceTimingLoading}
        />}
        <div className="service-map-span-list" role="region" aria-label="请求详情">{serviceTimingLoading && selectedTimingService
          ? <p className="service-map-span-loading" role="status">正在读取所选服务的请求…</p>
          : (selectedTimingService ? matchingTiming?.requests ?? [] : selectedTrace.spans).map(span => <article id={`trace-span-${span.span_id}`} tabIndex={-1} key={`${span.trace_id}-${span.span_id}`}>
          <div className="service-map-span-heading"><label className="span-select"><input type="checkbox" aria-label={`选择 ${span.name || span.span_id}`} checked={selectedSpanIds.some(item => item.trace_id === span.trace_id && item.span_id === span.span_id)} onChange={() => onToggleSpan?.({ trace_id: span.trace_id, span_id: span.span_id })}/><span>调查</span></label><strong>{span.service}</strong><span className={span.error ? 'call-status-error' : 'call-status-ok'}>{span.error ? 'ERROR' : 'OK'}</span><button type="button" className={`span-bookmark ${span.bookmarked ? 'bookmarked' : ''}`} aria-label={span.bookmarked ? '取消书签' : '添加书签'} aria-pressed={!!span.bookmarked} onClick={() => void toggleBookmark(span)}><Bookmark size={14}/>{span.bookmarked ? '已标记' : '书签'}</button></div>
          <span>{span.kind_name} · {span.name || 'Span'}</span><code>span {span.span_id} · parent {span.parent_span_id || 'none'}</code>
          <time>{new Date(span.start_time_unix_nano / 1_000_000).toLocaleString('zh-CN')}</time>
          <div className="span-annotation-controls">
            <label>标签<input aria-label={`${span.name || span.span_id} 标签`} value={(span.labels || []).join(', ')} onChange={event => updateSpan(span.span_id, { labels: event.target.value.split(',').map(label => label.trim()).filter(Boolean) })} placeholder="incident, latency"/></label>
            <label>严重性<select aria-label={`${span.name || span.span_id} 严重性`} value={span.severity || 'medium'} onChange={event => updateSpan(span.span_id, { severity: event.target.value as InvestigationSeverity })}><option value="low">低</option><option value="medium">中</option><option value="high">高</option><option value="critical">严重</option></select></label>
            <label className="span-note-field">备注<textarea aria-label={`${span.name || span.span_id} 备注`} rows={2} value={span.note || ''} onChange={event => updateSpan(span.span_id, { note: event.target.value })} placeholder="记录排查线索…"/></label>
            <button className="button secondary small" disabled={savingSpan === `${span.trace_id}/${span.span_id}`} onClick={() => void saveAnnotation(span)}>{savingSpan === `${span.trace_id}/${span.span_id}` ? <LoaderCircle size={12} className="spin"/> : null}保存标注</button>
          </div>
          {span.http_repro_available && <ReproCaseEditor traceId={span.trace_id} spanId={span.span_id}/>}
        </article>)}</div></section>}
      </aside>
    </div>
    {selectedTrace && flamegraphOpen && <TraceFlamegraph key={selectedTrace.trace_id} traceId={selectedTrace.trace_id}/>}
  </section>
}
