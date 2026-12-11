import { useEffect, useMemo, useRef, useState } from 'react'
import { Activity, ArrowDownRight, ArrowRight, ArrowUpRight, Clipboard, Clock3, Download, GitCompareArrows, LoaderCircle, RefreshCw, Search, XCircle } from 'lucide-react'
import TraceWaterfall from './TraceWaterfall'
import { api, downloadTraceComparisonReport } from './api'
import type { ServiceTraceSpan } from './types'
import './trace-comparison.css'

type TraceChoice = { trace_id: string; span_count: number; services: string[]; started_at: string }
type TraceSearchResult = { traces: TraceChoice[]; total: number }
type CompareSpan = {
  trace_id: string
  span_id: string
  name: string
  service: string
  start_time_unix_nano: number
  end_time_unix_nano: number
  duration_ms: number
  parent_span_id: string | null
  attributes: Record<string, unknown>
  resource_attributes?: Record<string, unknown>
  status_code: number
  error: boolean
}
type TraceSummary = {
  trace_id: string
  duration_ms: number
  critical_path_ms: number
  critical_path: CompareSpan[]
  services: { service: string; duration_ms: number; span_count: number; error_count: number }[]
}
type MatchKind = 'exact' | 'approximate' | 'added' | 'missing'
type SpanDelta = {
  match_key: string
  match_kind?: MatchKind
  name: string
  service: string
  baseline: CompareSpan | null
  current: CompareSpan | null
  baseline_attributes: Record<string, unknown>
  current_attributes: Record<string, unknown>
  attribute_deltas: {
    key: string
    baseline: unknown
    current: unknown
    baseline_present?: boolean
    current_present?: boolean
    scope?: 'span' | 'resource'
  }[]
  delta_ms: number | null
  delta_pct: number | null
  error_changed: boolean
  regressed: boolean
  on_critical_path: boolean
}
type TraceComparisonResult = {
  baseline: TraceSummary
  current: TraceSummary
  service_deltas: {
    service: string
    baseline_ms: number
    current_ms: number
    delta_ms: number
    delta_pct: number | null
    baseline_calls: number
    current_calls: number
    baseline_errors: number
    current_errors: number
  }[]
  span_deltas: SpanDelta[]
}

const formatMs = (value: number | null | undefined) => value === null || value === undefined ? '—' : `${value.toFixed(2)} ms`
const formatPercent = (value: number | null) => value === null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(1)}%`
const formatTime = (value: string) => new Date(value).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
const formatSpanTime = (value: number) => new Date(value / 1_000_000).toLocaleString('zh-CN', { hour12: false })
const formatAttribute = (value: unknown, present = value !== undefined) => present ? JSON.stringify(value) : '（不存在）'

function waterfallSpan(span: CompareSpan): ServiceTraceSpan {
  return {
    ...span,
    kind_name: '',
    http_status_code: null,
    grpc_status_code: null,
  }
}

function traceSpans(result: TraceComparisonResult, side: 'baseline' | 'current'): ServiceTraceSpan[] {
  const spans = result.span_deltas.flatMap(delta => delta[side] ? [waterfallSpan(delta[side])] : [])
  return [...new Map(spans.map(span => [span.span_id, span])).values()]
}

function OriginalSpanDetails({ label, span }: { label: string; span: CompareSpan | null }) {
  return <article className="trace-compare-original-span">
    <h3>{label}原始调用详情</h3>
    {span ? <>
      <dl>
        <div><dt>服务</dt><dd>{span.service}</dd></div>
        <div><dt>操作</dt><dd>{span.name}</dd></div>
        <div><dt>Span ID</dt><dd><code>{span.span_id}</code></dd></div>
        <div><dt>父 Span ID</dt><dd><code>{span.parent_span_id || '根调用'}</code></dd></div>
        <div><dt>开始时间</dt><dd>{formatSpanTime(span.start_time_unix_nano)}</dd></div>
        <div><dt>结束时间</dt><dd>{formatSpanTime(span.end_time_unix_nano)}</dd></div>
        <div><dt>耗时</dt><dd>{formatMs(span.duration_ms)}</dd></div>
        <div><dt>状态</dt><dd>{span.error ? '错误' : '正常'} · {span.status_code}</dd></div>
      </dl>
      <div className="trace-compare-original-attributes">
        <strong>Span 属性</strong><pre>{JSON.stringify(span.attributes, null, 2)}</pre>
        <strong>资源属性</strong><pre>{JSON.stringify(span.resource_attributes ?? {}, null, 2)}</pre>
      </div>
    </> : <p>这条链路中没有对应调用。</p>}
  </article>
}

function matchKind(span: SpanDelta): MatchKind {
  return span.match_kind ?? (!span.baseline ? 'added' : !span.current ? 'missing' : 'exact')
}

const matchKindLabels: Record<MatchKind, string> = {
  exact: '精确匹配',
  approximate: '近似对应',
  added: '新增调用',
  missing: '缺失调用',
}

function timelineHref(traceId: string, spanId: string) {
  const query = new URLSearchParams({ view: 'live_tail', trace_id: traceId, span_id: spanId })
  return `/?${query.toString()}#live-tail-span-${encodeURIComponent(spanId)}`
}

function TraceSummaryCard({ label, summary, current = false }: { label: string; summary: TraceSummary; current?: boolean }) {
  return <article className={`trace-compare-summary ${current ? 'current' : ''}`}>
    <div className="trace-compare-summary-heading"><span>{label}</span><code title={summary.trace_id}>{summary.trace_id}</code></div>
    <div className="trace-compare-summary-stats">
      <div><small>总耗时</small><strong>{formatMs(summary.duration_ms)}</strong></div>
      <div><small>关键路径</small><strong>{formatMs(summary.critical_path_ms)}</strong></div>
      <div><small>服务数</small><strong>{summary.services.length}</strong></div>
      <div><small>跨度数</small><strong>{summary.services.reduce((count, service) => count + service.span_count, 0)}</strong></div>
    </div>
    <div className="trace-compare-summary-path"><strong>关键路径</strong>{summary.critical_path.length
      ? <ol>{summary.critical_path.map(span => <li key={span.span_id}><span>{span.service} · {span.name}</span><code>{formatMs(span.duration_ms)}</code><a href={timelineHref(summary.trace_id, span.span_id)}>定位时间线</a></li>)}</ol>
      : <p>没有可展示的关键路径跨度</p>}
    </div>
  </article>
}

export default function TraceComparison() {
  const [traces, setTraces] = useState<TraceChoice[]>([])
  const [traceLoading, setTraceLoading] = useState(true)
  const [traceError, setTraceError] = useState('')
  const [traceSearch, setTraceSearch] = useState('')
  const [baselineId, setBaselineId] = useState(() => new URLSearchParams(window.location.search).get('baseline_trace_id') || '')
  const [currentId, setCurrentId] = useState(() => new URLSearchParams(window.location.search).get('current_trace_id') || '')
  const [result, setResult] = useState<TraceComparisonResult | null>(null)
  const [compareLoading, setCompareLoading] = useState(false)
  const [compareError, setCompareError] = useState('')
  const [serviceFilter, setServiceFilter] = useState('')
  const [minimumDelta, setMinimumDelta] = useState('')
  const [direction, setDirection] = useState<'all' | 'slower' | 'faster'>('all')
  const [errorFilter, setErrorFilter] = useState<'all' | 'has_error' | 'changed'>('all')
  const [selectedMatchKey, setSelectedMatchKey] = useState<string | null>(null)
  const [actionMessage, setActionMessage] = useState('')
  const [actionError, setActionError] = useState('')
  const autoCompare = useRef((() => {
    const query = new URLSearchParams(window.location.search)
    return query.get('view') === 'trace_compare' && !!query.get('baseline_trace_id') && !!query.get('current_trace_id')
  })())

  async function loadTraces() {
    setTraceLoading(true)
    setTraceError('')
    try {
      const response = await api<TraceSearchResult>('/traces/search')
      setTraces(response.traces)
      setBaselineId(selected => response.traces.some(trace => trace.trace_id === selected) ? selected : '')
      setCurrentId(selected => response.traces.some(trace => trace.trace_id === selected) ? selected : '')
    } catch (reason) {
      setTraceError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setTraceLoading(false)
    }
  }

  useEffect(() => { void loadTraces() }, [])

  const visibleTraces = useMemo(() => {
    const needle = traceSearch.trim().toLocaleLowerCase()
    if (!needle) return traces
    return traces.filter(trace => trace.trace_id === baselineId || trace.trace_id === currentId || `${trace.trace_id} ${trace.services.join(' ')}`.toLocaleLowerCase().includes(needle))
  }, [traces, traceSearch, baselineId, currentId])

  const selectedBaseline = traces.find(trace => trace.trace_id === baselineId)
  const selectedCurrent = traces.find(trace => trace.trace_id === currentId)
  const services = result ? [...new Set(result.span_deltas.map(span => span.service))].sort((a, b) => a.localeCompare(b, 'zh-CN')) : []
  const minimum = Number(minimumDelta)
  const visibleDeltas = result?.span_deltas.filter(span => {
    if (serviceFilter && span.service !== serviceFilter) return false
    if (minimumDelta && (!Number.isFinite(minimum) || span.delta_ms === null || Math.abs(span.delta_ms) < minimum)) return false
    if (direction === 'slower' && (span.delta_ms === null || span.delta_ms <= 0)) return false
    if (direction === 'faster' && (span.delta_ms === null || span.delta_ms >= 0)) return false
    if (errorFilter === 'has_error' && !span.baseline?.error && !span.current?.error) return false
    if (errorFilter === 'changed' && !span.error_changed) return false
    return true
  }) || []
  const selectedDelta = visibleDeltas.find(span => span.match_key === selectedMatchKey) || null
  const baselineSpans = result ? traceSpans(result, 'baseline') : []
  const currentSpans = result ? traceSpans(result, 'current') : []

  async function compare() {
    if (!baselineId || !currentId || baselineId === currentId) return
    setCompareLoading(true)
    setCompareError('')
    setResult(null)
    setSelectedMatchKey(null)
    try {
      const next = await api<TraceComparisonResult>('/traces/compare', {
        baseline_trace_id: baselineId,
        current_trace_id: currentId,
      })
      setResult(next)
      setServiceFilter('')
      setMinimumDelta('')
      setDirection('all')
      setErrorFilter('all')
    } catch (reason) {
      setCompareError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setCompareLoading(false)
    }
  }

  useEffect(() => {
    console.log('AUTO', autoCompare.current, traceLoading, traceError, traces.length, baselineId, currentId)
    if (!autoCompare.current || traceLoading || traceError || !traces.length) return
    autoCompare.current = false
    if (!selectedBaseline || !selectedCurrent) {
      setCompareError('分享链接中的链路不存在，请重新选择两条链路。')
      return
    }
    if (baselineId === currentId) {
      setCompareError('分享链接中的两条链路相同，请选择不同的链路进行比较。')
      return
    }
    void compare()
  }, [traceLoading, traceError, traces, selectedBaseline, selectedCurrent, baselineId, currentId])

  async function downloadReport() {
    setActionMessage('')
    setActionError('')
    try {
      await downloadTraceComparisonReport(result!.baseline.trace_id, result!.current.trace_id)
      setActionMessage('对比报告已下载。')
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : String(reason))
    }
  }

  async function copyShareLink() {
    setActionMessage('')
    setActionError('')
    const url = new URL('/', window.location.origin)
    url.search = new URLSearchParams({
      view: 'trace_compare',
      baseline_trace_id: result!.baseline.trace_id,
      current_trace_id: result!.current.trace_id,
    }).toString()
    try {
      await navigator.clipboard.writeText(url.toString())
      setActionMessage('比较分享链接已复制。')
    } catch {
      setActionError('复制分享链接失败，请确认浏览器允许访问剪贴板。')
    }
  }

  const selectionReady = selectedBaseline && selectedCurrent && baselineId !== currentId && !traceLoading

  return <section className="trace-comparison-page">
    <div className="trace-compare-toolbar">
      <div><GitCompareArrows size={17}/><span>选择已导入的链路，查看发布前后的耗时与属性变化。</span></div>
      <button className="button secondary small" onClick={() => void loadTraces()} disabled={traceLoading || compareLoading}><RefreshCw size={13} className={traceLoading ? 'trace-compare-spin' : ''}/>刷新链路</button>
    </div>

    <section className="trace-compare-picker">
      <div className="trace-compare-picker-heading"><div><h2>选择两条链路</h2><p>{traceLoading ? '正在读取已导入链路…' : `共找到 ${traces.length} 条已导入链路`}</p></div><label className="trace-compare-search"><Search size={14}/><input aria-label="搜索链路" placeholder="按链路 ID 或服务搜索" value={traceSearch} onChange={event => setTraceSearch(event.target.value)}/></label></div>
      {traceError && <div className="trace-compare-error" role="alert"><XCircle size={15}/>{traceError}</div>}
      <div className="trace-compare-selectors">
        <label><span>基线链路</span><select aria-label="基线链路" value={baselineId} onChange={event => { setBaselineId(event.target.value); setResult(null); setCompareError('') }} disabled={traceLoading || compareLoading}>
          <option value="">请选择基线链路</option>{visibleTraces.map(trace => <option key={trace.trace_id} value={trace.trace_id}>{formatTime(trace.started_at)} · {trace.services.join('、')} · {trace.span_count} 个跨度 · {trace.trace_id}</option>)}
        </select>{selectedBaseline && <small>{selectedBaseline.span_count} 个跨度 · {selectedBaseline.services.join('、')}</small>}</label>
        <ArrowRight className="trace-compare-pair-arrow" size={17}/>
        <label><span>当前链路</span><select aria-label="当前链路" value={currentId} onChange={event => { setCurrentId(event.target.value); setResult(null); setCompareError('') }} disabled={traceLoading || compareLoading}>
          <option value="">请选择当前链路</option>{visibleTraces.map(trace => <option key={trace.trace_id} value={trace.trace_id}>{formatTime(trace.started_at)} · {trace.services.join('、')} · {trace.span_count} 个跨度 · {trace.trace_id}</option>)}
        </select>{selectedCurrent && <small>{selectedCurrent.span_count} 个跨度 · {selectedCurrent.services.join('、')}</small>}</label>
        <button className="button primary trace-compare-submit" onClick={() => void compare()} disabled={!selectionReady || compareLoading}>
          {compareLoading ? <LoaderCircle size={15} className="trace-compare-spin"/> : <Activity size={15}/>}开始比较
        </button>
      </div>
      {!traces.length && !traceLoading && !traceError && <p className="trace-compare-empty">还没有已导入的链路。请前往服务地图导入 OTLP JSON。</p>}
      {baselineId && currentId && baselineId === currentId && <p className="trace-compare-hint">请选择两条不同的链路。</p>}
      {traceError && <p className="trace-compare-hint">仍可从左侧导航打开链路查询和调查工作台。</p>}
    </section>

    {compareError && <div className="trace-compare-error" role="alert"><XCircle size={15}/>{compareError}</div>}
    {compareLoading && <div className="trace-compare-loading"><LoaderCircle size={19} className="trace-compare-spin"/>正在计算链路差异…</div>}
    {result && <>
      <section className="trace-compare-results-heading"><div><span className="eyebrow">链路比较</span><h2>链路耗时与属性差异</h2></div><div className="trace-compare-result-actions">
        <span>正数表示当前链路耗时增加</span>
        <div><button type="button" className="button secondary small" onClick={() => void downloadReport()}><Download size={13}/>下载对比报告</button><button type="button" className="button secondary small" onClick={() => void copyShareLink()}><Clipboard size={13}/>复制分享链接</button></div>
        {actionMessage && <span className="trace-compare-action-message" role="status">{actionMessage}</span>}
        {actionError && <span className="trace-compare-action-error" role="alert">{actionError}</span>}
      </div></section>
      <section className="trace-compare-total-delta" aria-label="总耗时变化">
        <div><span>总耗时变化（当前 − 基线）</span><strong className={result.current.duration_ms > result.baseline.duration_ms ? 'delta-up' : result.current.duration_ms < result.baseline.duration_ms ? 'delta-down' : ''}>
          {result.current.duration_ms - result.baseline.duration_ms > 0 ? '+' : ''}{formatMs(result.current.duration_ms - result.baseline.duration_ms)}
        </strong></div>
        <small>基线 {formatMs(result.baseline.duration_ms)} <ArrowRight size={12}/> 当前 {formatMs(result.current.duration_ms)}</small>
      </section>
      <div className="trace-compare-summary-grid"><TraceSummaryCard label="基线" summary={result.baseline}/><TraceSummaryCard label="当前" summary={result.current} current/></div>

      <section className="trace-compare-service-panel">
        <header><div><h2>服务耗时变化</h2><p>按服务汇总跨度耗时之和与错误数</p></div><span>{result.service_deltas.length} 个服务</span></header>
        <div className="trace-compare-table-scroll"><table><thead><tr><th>服务</th><th>基线耗时</th><th>当前耗时</th><th>变化</th><th>变化率</th><th>调用次数（基线 → 当前）</th><th>错误数（基线 → 当前）</th></tr></thead><tbody>
          {result.service_deltas.map(service => <tr key={service.service}><td>{service.service}</td><td>{formatMs(service.baseline_ms)}</td><td>{formatMs(service.current_ms)}</td><td className={service.delta_ms > 0 ? 'delta-up' : service.delta_ms < 0 ? 'delta-down' : ''}>{service.delta_ms > 0 ? <ArrowUpRight size={13}/> : service.delta_ms < 0 ? <ArrowDownRight size={13}/> : null}{formatMs(service.delta_ms)}</td><td>{formatPercent(service.delta_pct)}</td><td>{service.baseline_calls} → {service.current_calls}</td><td>{service.baseline_errors} → {service.current_errors}</td></tr>)}
        </tbody></table></div>
      </section>

      <section className="trace-compare-spans-panel">
        <header><div><h2>跨度配对与属性差异</h2><p>按服务、耗时变化和错误状态筛选，点击链接定位对应时间线</p></div><span>{visibleDeltas.length} / {result.span_deltas.length} 条</span></header>
        <div className="trace-compare-filters">
          <label>服务<select aria-label="按服务筛选" value={serviceFilter} onChange={event => setServiceFilter(event.target.value)}><option value="">全部服务</option>{services.map(service => <option key={service} value={service}>{service}</option>)}</select></label>
          <label>最小耗时变化<input aria-label="最小耗时变化（毫秒）" type="number" min="0" step="0.1" placeholder="不限" value={minimumDelta} onChange={event => setMinimumDelta(event.target.value)}/></label>
          <label>变化方向<select aria-label="耗时变化方向" value={direction} onChange={event => setDirection(event.target.value as typeof direction)}><option value="all">全部</option><option value="slower">当前变慢</option><option value="faster">当前变快</option></select></label>
          <label>错误状态<select aria-label="按错误状态筛选" value={errorFilter} onChange={event => setErrorFilter(event.target.value as typeof errorFilter)}><option value="all">全部</option><option value="has_error">包含错误</option><option value="changed">错误状态变化</option></select></label>
        </div>
        {visibleDeltas.length ? <div className="trace-compare-delta-list">{visibleDeltas.map(span => <article className={`trace-compare-delta ${span.error_changed ? 'has-error-change' : ''}${selectedMatchKey === span.match_key ? ' selected' : ''}`} key={span.match_key}>
          <div className="trace-compare-delta-heading"><div><span>{span.service}</span><h3>{span.name}</h3><span className={`trace-compare-match-kind ${matchKind(span)}`}>{matchKindLabels[matchKind(span)]}</span>{span.on_critical_path && <i>关键路径</i>}</div><strong className={span.delta_ms === null ? '' : span.delta_ms > 0 ? 'delta-up' : span.delta_ms < 0 ? 'delta-down' : ''}>{span.delta_ms === null ? matchKind(span) === 'missing' ? '已移除' : '新增' : `${span.delta_ms > 0 ? '+' : ''}${formatMs(span.delta_ms)}`}<small>{formatPercent(span.delta_pct)}</small></strong></div>
          <button type="button" className="trace-compare-select-delta" aria-pressed={selectedMatchKey === span.match_key} onClick={() => setSelectedMatchKey(span.match_key)}>
            {selectedMatchKey === span.match_key ? '正在并排查看' : '并排查看调用'}
          </button>
          <div className="trace-compare-delta-sides">
            <div><span>基线 · {formatMs(span.baseline?.duration_ms)}{span.baseline?.error ? ' · 错误' : ''}</span>{span.baseline ? <a href={timelineHref(span.baseline.trace_id, span.baseline.span_id)}>查看基线时间线 <ArrowRight size={12}/></a> : <small>未找到配对跨度</small>}</div>
            <div><span>当前 · {formatMs(span.current?.duration_ms)}{span.current?.error ? ' · 错误' : ''}</span>{span.current ? <a href={timelineHref(span.current.trace_id, span.current.span_id)}>查看当前时间线 <ArrowRight size={12}/></a> : <small>未找到配对跨度</small>}</div>
          </div>
          <div className="trace-compare-attributes"><strong>属性变化</strong>{span.attribute_deltas.length ? <div>{span.attribute_deltas.map(attribute => <div className="trace-compare-attribute" key={`${attribute.scope ?? 'span'}:${attribute.key}`}><code>{attribute.scope === 'resource' ? '资源 · ' : ''}{attribute.key}</code><span title={formatAttribute(attribute.baseline, attribute.baseline_present)}>{formatAttribute(attribute.baseline, attribute.baseline_present)}</span><ArrowRight size={12}/><span title={formatAttribute(attribute.current, attribute.current_present)}>{formatAttribute(attribute.current, attribute.current_present)}</span></div>)}</div> : <p>属性无变化</p>}</div>
        </article>)}</div> : <div className="trace-compare-no-results"><Clock3 size={17}/><span>没有符合当前筛选条件的跨度差异。</span></div>}
      </section>
      {selectedDelta && <section className="trace-compare-selected-panel" aria-label="所选调用并排详情">
        <header><div><h2>所选调用并排详情</h2><p>{selectedDelta.service} · {selectedDelta.name} · {matchKindLabels[matchKind(selectedDelta)]}</p></div></header>
        <div className="trace-compare-selected-sides">
          <div className="trace-compare-selected-side">
            <TraceWaterfall
              traceId={result.baseline.trace_id}
              spans={baselineSpans}
              title="基线时间线"
              idPrefix="trace-compare-baseline"
              selectedSpanId={selectedDelta.baseline?.span_id}
              readOnly
            />
            <OriginalSpanDetails label="基线" span={selectedDelta.baseline}/>
          </div>
          <div className="trace-compare-selected-side">
            <TraceWaterfall
              traceId={result.current.trace_id}
              spans={currentSpans}
              title="当前时间线"
              idPrefix="trace-compare-current"
              selectedSpanId={selectedDelta.current?.span_id}
              readOnly
            />
            <OriginalSpanDetails label="当前" span={selectedDelta.current}/>
          </div>
        </div>
      </section>}
    </>}
  </section>
}
