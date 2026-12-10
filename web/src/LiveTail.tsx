import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowUpRight, Check, CirclePause, CirclePlay, Clock3, Copy, LoaderCircle, Radio, RefreshCw, Search, SquareArrowOutUpRight } from 'lucide-react'
import { api } from './api'
import type { LiveTailResponse, LiveTrace, ServiceTraceSpan } from './types'
import './live-tail.css'

type TraceDetail = { trace_id: string; spans: ServiceTraceSpan[] }
type StatusFilter = '' | 'error' | 'ok'

const traceUrl = (traceId: string) => `/?view=service_map&trace_id=${encodeURIComponent(traceId)}`
const traceCompareUrl = (side: 'baseline_trace_id' | 'current_trace_id', traceId: string) => `/?view=trace_compare&${side}=${encodeURIComponent(traceId)}`
const investigationUrl = (trace: LiveTrace) => trace.investigation_url || (trace.investigation_id
  ? `/?view=service_map&investigation=${encodeURIComponent(trace.investigation_id)}`
  : traceUrl(trace.trace_id))
const latency = (trace: LiveTrace) => trace.latency_ms ?? trace.duration_ms ?? null
const hasError = (trace: LiveTrace) => trace.error ?? String(trace.status).toLowerCase() === 'error'
const formatLatency = (value: number | null) => value === null ? '—' : `${value.toFixed(value < 10 ? 2 : 1)} ms`
const formatTime = (value?: string) => value ? new Date(value).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'

export default function LiveTail() {
  const [traces, setTraces] = useState<LiveTrace[]>([])
  const [selectedId, setSelectedId] = useState(() => new URLSearchParams(window.location.search).get('trace_id') || '')
  const [selectedSpanId] = useState(() => new URLSearchParams(window.location.search).get('span_id') || '')
  const [copiedLink, setCopiedLink] = useState('')
  const [selectedSummary, setSelectedSummary] = useState<LiveTrace | null>(null)
  const [detail, setDetail] = useState<TraceDetail | null>(null)
  const [cursor, setCursor] = useState('')
  const cursorRef = useRef('')
  const [follow, setFollow] = useState(true)
  const [newestFirst, setNewestFirst] = useState(true)
  const [intervalSeconds, setIntervalSeconds] = useState(2)
  const [service, setService] = useState('')
  const [operation, setOperation] = useState('')
  const [status, setStatus] = useState<StatusFilter>('')
  const [minDuration, setMinDuration] = useState('')
  const [maxDuration, setMaxDuration] = useState('')
  const [search, setSearch] = useState('')
  const [manualRefresh, setManualRefresh] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [lastUpdated, setLastUpdated] = useState('')
  const querySignature = JSON.stringify([service, operation, status, minDuration, maxDuration, search, newestFirst, selectedId])
  const previousQueryRef = useRef('')
  const previousRefreshRef = useRef(manualRefresh)

  useEffect(() => {
    const queryChanged = previousQueryRef.current !== querySignature
    const refreshChanged = previousRefreshRef.current !== manualRefresh
    previousQueryRef.current = querySignature
    previousRefreshRef.current = manualRefresh
    if (!follow && !queryChanged && !refreshChanged) return
    let disposed = false
    let inFlight = false
    const load = async () => {
      if (inFlight) return
      inFlight = true
      const params = new URLSearchParams({ newest_first: String(newestFirst), limit: '100' })
      if (cursorRef.current) params.set('cursor', cursorRef.current)
      if (selectedId) params.set('selected_trace_id', selectedId)
      if (service.trim()) params.set('service', service.trim())
      if (operation.trim()) params.set('operation', operation.trim())
      if (status) params.set('status', status)
      if (search.trim()) params.set('search', search.trim())
      const min = Number(minDuration)
      const max = Number(maxDuration)
      if (minDuration && Number.isFinite(min) && min >= 0) params.set('min_duration_ms', String(min))
      if (maxDuration && Number.isFinite(max) && max >= 0) params.set('max_duration_ms', String(max))
      try {
        const response = await api<LiveTailResponse>(`/traces/live-tail?${params}`)
        if (disposed) return
        setTraces(response.traces)
        if (response.selected_trace) setSelectedSummary(response.selected_trace)
        if (response.cursor !== null) {
          cursorRef.current = response.cursor
          setCursor(response.cursor)
        }
        setLastUpdated(new Date().toISOString())
        setError('')
      } catch (reason) {
        if (!disposed) setError(reason instanceof Error ? reason.message : String(reason))
      } finally {
        inFlight = false
        if (!disposed) setLoading(false)
      }
    }
    void load()
    const timer = follow ? window.setInterval(() => void load(), intervalSeconds * 1000) : undefined
    return () => { disposed = true; if (timer) window.clearInterval(timer) }
  }, [follow, intervalSeconds, manualRefresh, maxDuration, minDuration, newestFirst, operation, querySignature, search, selectedId, service, status])

  useEffect(() => {
    const matchingTrace = traces.find(trace => trace.trace_id === selectedId)
    if (matchingTrace) setSelectedSummary(matchingTrace)
  }, [selectedId, traces])

  useEffect(() => {
    if (!selectedId) { setDetail(null); setDetailError(''); return }
    let disposed = false
    setDetail(null)
    setDetailError('')
    api<TraceDetail>(`/traces/${encodeURIComponent(selectedId)}`).then(result => {
      if (!disposed) setDetail(result)
    }).catch(reason => {
      if (!disposed) setDetailError(reason instanceof Error ? reason.message : String(reason))
    })
    return () => { disposed = true }
  }, [selectedId])

  useEffect(() => {
    if (!detail || !selectedSpanId) return
    window.requestAnimationFrame(() => document.getElementById(`live-tail-span-${selectedSpanId}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }))
  }, [detail, selectedSpanId])

  const selectedTrace = traces.find(trace => trace.trace_id === selectedId) || selectedSummary
  const copyShareLink = async (spanId?: string) => {
    try {
      const params = new URLSearchParams()
      if (spanId) params.set('span_id', spanId)
      const query = params.toString()
      const suffix = query ? `?${query}` : ''
      const result = await api<{ url: string }>(`/traces/${encodeURIComponent(selectedId)}/share-link${suffix}`)
      await navigator.clipboard.writeText(new URL(result.url, window.location.origin).toString())
      setCopiedLink(spanId ? `span:${spanId}` : 'trace')
    } catch {
      setCopiedLink(spanId ? `failed-span:${spanId}` : 'failed-trace')
    }
  }
  const hasFilters = Boolean(service.trim() || operation.trim() || status || minDuration || maxDuration || search.trim())
  const orderedTraces = [...traces].sort((a, b) => {
    const diff = Date.parse(b.arrived_at || b.started_at) - Date.parse(a.arrived_at || a.started_at)
    return newestFirst ? diff : -diff
  })

  return <section className="live-tail-page" aria-label="实时 Trace 流">
    <div className="live-tail-toolbar">
      <div className="live-tail-stream-state"><span className={follow ? 'live-tail-dot active' : 'live-tail-dot'} />{follow ? '正在跟随新 Trace' : '已暂停'}<span className="live-tail-divider">·</span><span>{lastUpdated ? `更新于 ${formatTime(lastUpdated)}` : '等待数据'}</span></div>
      <div className="live-tail-controls">
        <label>刷新间隔<select aria-label="刷新间隔" value={intervalSeconds} onChange={event => setIntervalSeconds(Number(event.target.value))}><option value={1}>1 秒</option><option value={2}>2 秒</option><option value={5}>5 秒</option><option value={10}>10 秒</option><option value={30}>30 秒</option></select></label>
        <button className="button secondary small" onClick={() => setNewestFirst(value => !value)} aria-pressed={newestFirst}><Activity size={13}/>{newestFirst ? '最新优先' : '最早优先'}</button>
        <button className="button secondary small" onClick={() => setManualRefresh(value => value + 1)}><RefreshCw size={13}/>刷新</button>
        <button className="button primary small" onClick={() => setFollow(value => !value)}>{follow ? <CirclePause size={14} /> : <CirclePlay size={14} />}{follow ? '暂停' : '继续跟随'}</button>
      </div>
    </div>

    <div className="live-tail-filters" aria-label="筛选 Trace">
      <label className="live-tail-search"><Search size={14}/><input aria-label="文本过滤" placeholder="搜索 Trace ID、服务或操作" value={search} onChange={event => setSearch(event.target.value)}/></label>
      <label>服务<input aria-label="服务过滤" list="live-tail-services" placeholder="全部服务" value={service} onChange={event => setService(event.target.value)}/><datalist id="live-tail-services">{[...new Set(traces.flatMap(trace => trace.services))].sort().map(name => <option key={name} value={name}/>)}</datalist></label>
      <label>操作<input aria-label="操作过滤" placeholder="全部操作" value={operation} onChange={event => setOperation(event.target.value)}/></label>
      <label>状态<select aria-label="状态过滤" value={status} onChange={event => setStatus(event.target.value as StatusFilter)}><option value="">全部</option><option value="error">错误</option><option value="ok">正常</option></select></label>
      <div className="live-tail-duration"><span>延迟 ms</span><input aria-label="最短延迟" type="number" min="0" placeholder="最小" value={minDuration} onChange={event => setMinDuration(event.target.value)}/><span>–</span><input aria-label="最长延迟" type="number" min="0" placeholder="最大" value={maxDuration} onChange={event => setMaxDuration(event.target.value)}/></div>
    </div>

    {error && <div className="live-tail-error" role="alert">{error}</div>}
    <div className="live-tail-layout">
      <section className="live-tail-feed" aria-label="新到达 Trace">
        <header><div><h2>到达记录</h2><span>{traces.length} 条 · 游标 {cursor ? cursor.slice(0, 12) : '等待首批数据'}</span></div><span className="live-tail-follow-label">{follow ? <><Radio size={12}/>跟随中</> : '已暂停'}</span></header>
        {loading && traces.length === 0 ? <div className="live-tail-empty"><LoaderCircle className="spin" size={17}/>正在读取 Trace…</div>
          : orderedTraces.length ? <div className="live-tail-list">{orderedTraces.map(trace => {
            const isError = hasError(trace)
            const detailHref = trace.detail_url || traceUrl(trace.trace_id)
            return <article className={`live-tail-item ${selectedId === trace.trace_id ? 'selected' : ''}`} key={trace.trace_id}>
                <button className="live-tail-item-main" onClick={() => { setSelectedSummary(trace); setSelectedId(trace.trace_id) }} aria-pressed={selectedId === trace.trace_id}>
                <span className={`live-tail-error-badge ${isError ? 'error' : 'ok'}`}>{isError ? '错误' : '正常'}</span>
                <span className="live-tail-operation"><strong>{trace.operation || '未命名操作'}</strong>{trace.is_new && <i>新</i>}<small>{trace.services.join(' · ') || '未知服务'}</small></span>
                <span className="live-tail-latency">{formatLatency(latency(trace))}</span>
                <code>{trace.trace_id}</code>
                <time>{formatTime(trace.arrived_at || trace.started_at)}</time>
              </button>
              <div className="live-tail-item-links"><a href={detailHref} target="_blank" rel="noreferrer" aria-label={`打开 Trace ${trace.trace_id} 时间线`}>时间线 <SquareArrowOutUpRight size={11}/></a><a href={investigationUrl(trace)} target="_blank" rel="noreferrer" aria-label={`打开 Trace ${trace.trace_id} 调查工作区`}>调查工作区 <ArrowUpRight size={11}/></a><a href={traceCompareUrl('baseline_trace_id', trace.trace_id)} aria-label={`将 Trace ${trace.trace_id} 设为基线`}>设为基线</a><a href={traceCompareUrl('current_trace_id', trace.trace_id)} aria-label={`将 Trace ${trace.trace_id} 设为当前`}>设为当前</a></div>
            </article>
          })}</div> : <div className="live-tail-empty"><Radio size={18}/>{hasFilters ? '当前筛选没有匹配的 Trace' : '等待 Trace 到达'}</div>}
      </section>

      <section className="live-tail-detail" aria-label="选中 Trace 详情">
        {!selectedId ? <div className="live-tail-detail-empty"><Clock3 size={20}/><strong>选择一条 Trace</strong><span>查看 spans 时间线，或直接打开完整详情与调查工作区。</span></div>
          : <>
            <header><div><span className="eyebrow">Trace 详情</span><h2>{selectedId}</h2></div><div className="live-tail-detail-actions"><button className="button secondary small live-tail-share-button" onClick={() => void copyShareLink()} aria-label="复制链路链接">{copiedLink === 'trace' ? <Check size={12}/> : <Copy size={12}/ >}{copiedLink === 'trace' ? '已复制' : copiedLink === 'failed-trace' ? '复制失败' : '复制链路链接'}</button>{selectedTrace && <span className={`live-tail-error-badge ${hasError(selectedTrace) ? 'error' : 'ok'}`}>{hasError(selectedTrace) ? '错误' : '正常'}</span>}</div></header>
            {detailError ? <div className="live-tail-error" role="alert">{detailError}</div> : !detail ? <div className="live-tail-empty"><LoaderCircle className="spin" size={16}/>正在读取时间线…</div> : <>
              <div className="live-tail-detail-meta"><span>{selectedTrace?.operation || 'Trace 时间线'}</span><span>{selectedTrace?.services.join(' · ')}</span><span>{formatLatency(selectedTrace ? latency(selectedTrace) : null)}</span></div>
              <div className="live-tail-timeline">{detail.spans.map(span => <article id={`live-tail-span-${span.span_id}`} key={span.span_id} className={`${span.error ? 'has-error' : ''} ${span.span_id === selectedSpanId ? 'is-error-focus' : ''}`}><span className="live-tail-timeline-node"/><div><strong>{span.service} · {span.name || span.span_id}</strong>{span.span_id === selectedSpanId && <i className="live-tail-span-focus-label">目标 span</i>}<small>{span.kind_name} · {span.error ? 'ERROR' : 'OK'} · {((span.end_time_unix_nano - span.start_time_unix_nano) / 1_000_000).toFixed(2)} ms</small>{span.error_message && <p>{span.error_message}</p>}<button className="live-tail-share-button" onClick={() => void copyShareLink(span.span_id)} aria-label={`复制调用 ${span.span_id} 的分享链接`}>{copiedLink === `span:${span.span_id}` ? <Check size={11}/> : <Copy size={11}/ >}{copiedLink === `span:${span.span_id}` ? '已复制' : copiedLink === `failed-span:${span.span_id}` ? '复制失败' : '复制调用链接'}</button></div><time>{formatTime(new Date(span.start_time_unix_nano / 1_000_000).toISOString())}</time></article>)}</div>
              <div className="live-tail-detail-links"><a href={selectedTrace?.detail_url || traceUrl(selectedId)} target="_blank" rel="noreferrer">打开完整时间线 <ArrowUpRight size={12}/></a>{selectedTrace && <a href={investigationUrl(selectedTrace)} target="_blank" rel="noreferrer">打开调查工作区 <ArrowUpRight size={12}/></a>}<a href={traceCompareUrl('baseline_trace_id', selectedId)}>设为基线</a><a href={traceCompareUrl('current_trace_id', selectedId)}>设为当前</a></div>
            </>}
          </>}
      </section>
    </div>
  </section>
}
