import { useEffect, useRef, useState } from 'react'
import { AlertCircle, ArrowRight, Bookmark, Clock3, FileJson2, LoaderCircle, Search, Share2 } from 'lucide-react'
import { api, importTraceFile } from './api'
import type { InvestigationSeverity, InvestigationSpanRef, ServiceCall, ServiceMapData, ServiceMapEdge, ServiceTraceSpan } from './types'
import './service-map.css'

type EdgeDetails = { edge: ServiceMapEdge; calls: ServiceCall[]; trace_ids: string[] }
type TraceDetails = { trace_id: string; spans: ServiceTraceSpan[] }
type ImportResult = { import_id: string; accepted: number; rejected: number; summary: Record<string, number> }

function formatDuration(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${value.toFixed(2)} ms`
}

function rangeQuery(from: string, until: string) {
  const query = new URLSearchParams()
  if (from && Number.isFinite(Date.parse(from))) query.set('after', String(Date.parse(from) / 1000))
  if (until && Number.isFinite(Date.parse(until))) query.set('before', String(Date.parse(until) / 1000))
  return query.toString() ? `?${query}` : ''
}

function point(index: number, count: number) {
  const angle = -Math.PI / 2 + (index * Math.PI * 2) / Math.max(count, 1)
  return { x: 390 + Math.cos(angle) * 290, y: 218 + Math.sin(angle) * 142 }
}

export default function ServiceMap({ refreshKey = 0, selectedSpanIds = [], onToggleSpan }: {
  refreshKey?: number
  selectedSpanIds?: InvestigationSpanRef[]
  onToggleSpan?: (span: InvestigationSpanRef) => void
}) {
  const fileInput = useRef<HTMLInputElement>(null)
  const [data, setData] = useState<ServiceMapData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')
  const [from, setFrom] = useState('')
  const [until, setUntil] = useState('')
  const [selectedEdge, setSelectedEdge] = useState('')
  const [edgeDetails, setEdgeDetails] = useState<EdgeDetails | null>(null)
  const [selectedTrace, setSelectedTrace] = useState<TraceDetails | null>(null)
  const [importing, setImporting] = useState(false)
  const [imported, setImported] = useState('')
  const [manualRefresh, setManualRefresh] = useState(0)
  const [savingSpan, setSavingSpan] = useState('')

  useEffect(() => {
    let disposed = false
    if (from && until && Date.parse(from) > Date.parse(until)) {
      setError('结束时间必须晚于开始时间。')
      setLoading(false)
      return
    }
    setLoading(true)
    api<ServiceMapData>(`/service-map${rangeQuery(from, until)}`).then(result => {
      if (!disposed) {
        setData(result)
        setError('')
        setSelectedEdge(current => result.edges.some(edge => edge.id === current) ? current : '')
      }
    }).catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setLoading(false) })
    return () => { disposed = true }
  }, [from, until, refreshKey, imported, manualRefresh])

  useEffect(() => {
    let disposed = false
    if (!selectedEdge) { setEdgeDetails(null); return }
    api<EdgeDetails>(`/service-map/edges/${encodeURIComponent(selectedEdge)}${rangeQuery(from, until)}`)
      .then(result => { if (!disposed) { setEdgeDetails(result); setSelectedTrace(null) } })
      .catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
    return () => { disposed = true }
  }, [selectedEdge, from, until, imported, refreshKey, manualRefresh])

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
    try { setSelectedTrace(await api<TraceDetails>(`/traces/${encodeURIComponent(traceId)}`)) }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
  }

  function updateSpan(spanId: string, changes: Partial<ServiceTraceSpan>) {
    setSelectedTrace(current => current && ({ ...current, spans: current.spans.map(span => span.span_id === spanId ? { ...span, ...changes } : span) }))
  }

  async function toggleBookmark(span: ServiceTraceSpan) {
    const bookmarked = !span.bookmarked
    const annotation = { bookmarked, labels: span.labels || [], note: span.note || '', severity: span.severity || 'medium' as InvestigationSeverity }
    updateSpan(span.span_id, annotation)
    try {
      const saved = await api<Partial<ServiceTraceSpan>>(`/traces/${encodeURIComponent(span.trace_id)}/spans/${encodeURIComponent(span.span_id)}/annotation`, annotation, 'PUT')
      updateSpan(span.span_id, { ...annotation, ...saved })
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
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally { setSavingSpan('') }
  }

  const query = search.trim().toLowerCase()
  const edges = (data?.edges || []).filter(edge => !query || `${edge.source} ${edge.target}`.toLowerCase().includes(query))
  const matchingServices = (data?.nodes || []).filter(node => !query || node.service.toLowerCase().includes(query))
  const serviceNames = [...new Set([...matchingServices.map(node => node.service), ...edges.flatMap(edge => [edge.source, edge.target])])]
  const points = new Map(serviceNames.map((service, index) => [service, point(index, serviceNames.length)]))
  const nodes = (data?.nodes || []).filter(node => serviceNames.includes(node.service))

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
      <input ref={fileInput} className="service-map-file" type="file" accept="application/json,.json" aria-label="选择 OTLP JSON 文件" onChange={event => void importFile(event.target.files?.[0])}/>
      <button className="button primary" onClick={() => fileInput.current?.click()} disabled={importing}>
        {importing ? <LoaderCircle size={15} className="spin"/> : <FileJson2 size={15}/>}导入 OTLP JSON
      </button>
    </div>
    {error && <div className="service-map-error" role="alert"><AlertCircle size={15}/>{error}</div>}
    {imported && <div className="service-map-success">{imported}</div>}
    <div className="service-map-layout">
      <section className="service-map-graph" aria-label="服务调用图">
        <div className="service-map-graph-heading"><div><h2>服务调用</h2><span>{data?.span_count.toLocaleString('zh-CN') || 0} spans · {edges.length} 条关系</span></div><button className="icon-button" title="刷新服务图" aria-label="刷新服务图" onClick={() => setManualRefresh(value => value + 1)}><Share2 size={16}/></button></div>
        {loading ? <div className="service-map-empty"><LoaderCircle className="spin" size={20}/>正在读取导入的 spans…</div>
          : !edges.length && !nodes.length ? <div className="service-map-empty"><Share2 size={24}/><strong>{data?.span_count ? '没有匹配的服务或调用关系' : '导入 trace 后查看调用关系'}</strong><span>{data?.span_count ? '调整服务搜索或时间范围。' : '选择 OTLP JSON 导出文件，或将本地服务 trace 导入此视图。'}</span></div>
            : <svg className="service-map-svg" viewBox="0 0 780 440" role="img" aria-label="可点击的服务调用关系图">
              <defs><marker id="service-map-arrow" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="context-stroke"/></marker></defs>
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
                  onClick={() => setSelectedEdge(edge.id)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelectedEdge(edge.id) } }}>
                  <path className="service-map-hit" d={path}/><path className="service-map-line" d={path} markerEnd="url(#service-map-arrow)"/>
                  <text x={control.x} y={control.y - 7} textAnchor="middle" className="service-map-edge-label">{edge.calls} calls · {edge.errors} errors</text>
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
            </svg>}
        <div className="service-map-legend"><span><i className="legend-observed"/>Observed cross-service call</span><span><i className="legend-unknown"/>Missing parent</span><span>Durations use the observed client span</span></div>
      </section>
      <aside className="service-map-details" aria-live="polite">
        {!edgeDetails ? <div className="service-map-empty"><ArrowRight size={19}/><strong>选择一条连接</strong><span>查看边缘计数和对应的 trace。</span></div> : <>
          <div className="service-map-detail-heading"><span className="eyebrow">{edgeDetails.edge.relation === 'missing_parent' ? 'UNKNOWN PARENT' : 'OBSERVED RELATION'}</span><h2>{edgeDetails.edge.source}<ArrowRight size={16}/>{edgeDetails.edge.target}</h2><div className="service-map-stats"><span><strong>{edgeDetails.edge.calls}</strong> calls</span><span className="service-map-error-count"><strong>{edgeDetails.edge.errors}</strong> errors</span></div></div>
          <div className="service-map-duration"><Clock3 size={14}/><div><strong>Observed client-span duration</strong><span>{edgeDetails.edge.client_duration_ms.count ? `${formatDuration(edgeDetails.edge.client_duration_ms.average)} avg · ${formatDuration(edgeDetails.edge.client_duration_ms.min)}–${formatDuration(edgeDetails.edge.client_duration_ms.max)}` : 'No client-span duration recorded'}</span></div></div>
          <div className="service-map-call-list">{edgeDetails.calls.map(call => <article className={`service-map-call ${call.error ? 'call-error' : ''}`} key={`${call.trace_id}-${call.span_id}`}>
            <div><span className={call.error ? 'call-status-error' : 'call-status-ok'}>{call.error ? 'ERROR' : 'OK'}</span><time>{new Date(call.started_at).toLocaleString('zh-CN')}</time></div>
            <strong>{call.name || 'Span'}</strong>
            {call.duration_ms !== null && <span className="service-map-call-duration">Observed client span · {formatDuration(call.duration_ms)}</span>}
            <code>{call.trace_id.slice(0, 16)}…</code>
            <button className="link-button" onClick={() => void openTrace(call.trace_id)}>查看实际 spans <ArrowRight size={12}/></button>
          </article>)}</div>
          {selectedTrace && <section className="service-map-trace-detail"><div><span className="eyebrow">TRACE DETAIL</span><button className="link-button" onClick={() => setSelectedTrace(null)}>关闭</button></div><h3>{selectedTrace.trace_id}</h3><div className="service-map-span-list">{selectedTrace.spans.map(span => {
            const selected = selectedSpanIds.some(item => item.trace_id === span.trace_id && item.span_id === span.span_id)
            const annotationKey = `${span.trace_id}/${span.span_id}`
            return <article key={annotationKey}>
              <div className="service-map-span-heading"><label className="span-select"><input type="checkbox" aria-label={`选择 ${span.name || span.span_id}`} checked={selected} onChange={() => onToggleSpan?.({ trace_id: span.trace_id, span_id: span.span_id })}/><span>调查</span></label><strong>{span.service}</strong><span className={span.error ? 'call-status-error' : 'call-status-ok'}>{span.error ? 'ERROR' : 'OK'}</span><button type="button" className={`span-bookmark ${span.bookmarked ? 'bookmarked' : ''}`} aria-label={span.bookmarked ? '取消书签' : '添加书签'} aria-pressed={!!span.bookmarked} onClick={() => void toggleBookmark(span)}><Bookmark size={14}/>{span.bookmarked ? '已标记' : '书签'}</button></div>
              <span>{span.kind_name} · {span.name || 'Span'}</span><code>span {span.span_id} · parent {span.parent_span_id || 'none'}</code>
              <time>{new Date(span.start_time_unix_nano / 1_000_000).toLocaleString('zh-CN')}</time>
              <div className="span-annotation-controls">
                <label>标签<input aria-label={`${span.name || span.span_id} 标签`} value={(span.labels || []).join(', ')} onChange={event => updateSpan(span.span_id, { labels: event.target.value.split(',').map(label => label.trim()).filter(Boolean) })} placeholder="incident, latency"/></label>
                <label>严重性<select aria-label={`${span.name || span.span_id} 严重性`} value={span.severity || 'medium'} onChange={event => updateSpan(span.span_id, { severity: event.target.value as InvestigationSeverity })}><option value="low">低</option><option value="medium">中</option><option value="high">高</option><option value="critical">严重</option></select></label>
                <label className="span-note-field">备注<textarea aria-label={`${span.name || span.span_id} 备注`} rows={2} value={span.note || ''} onChange={event => updateSpan(span.span_id, { note: event.target.value })} placeholder="记录排查线索…"/></label>
                <button className="button secondary small" disabled={savingSpan === annotationKey} onClick={() => void saveAnnotation(span)}>{savingSpan === annotationKey ? <LoaderCircle size={12} className="spin"/> : null}保存标注</button>
              </div>
            </article>
          })}</div></section>}
        </>}
      </aside>
    </div>
  </section>
}
