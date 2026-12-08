import { useEffect, useState } from 'react'
import { ArrowUpRight, Clock3, LoaderCircle, RefreshCw, Server, TriangleAlert } from 'lucide-react'
import { api } from './api'
import type { ServiceTraceSpan } from './types'
import './route-latency.css'

type SortKey = 'request_count' | 'p95' | 'error_rate'
type RangeWindow = '15m' | '1h' | '24h' | '7d' | 'all'

type RouteRow = {
  service_name: string
  route: string | null
  route_status?: 'normalized' | 'untemplated'
  operation_name?: string
  method?: string | null
  request_count: number
  error_count: number
  error_rate: number
  p50_ms: number | null
  p95_ms: number | null
  slowest_trace_id: string | null
  slowest_span_id: string | null
  slowest_duration_ms?: number | null
  slowest_started_at: string | null
}

type RouteLatencyResponse = {
  services: string[]
  routes: RouteRow[]
  start: string
  end: string
  sort: SortKey
  percentile_method?: string
}

type TraceDetail = { trace_id: string; spans: ServiceTraceSpan[] }

const rangeLabels: Record<RangeWindow, string> = {
  '15m': '最近 15 分钟',
  '1h': '最近 1 小时',
  '24h': '最近 24 小时',
  '7d': '最近 7 天',
  all: '全部时间',
}

const sortLabels: Record<SortKey, string> = {
  request_count: '请求量',
  p95: 'P95 耗时',
  error_rate: '错误率',
}

function timeBounds(range: RangeWindow) {
  const end = Date.now()
  const duration = range === 'all' ? end : { '15m': 15 * 60_000, '1h': 60 * 60_000, '24h': 24 * 60 * 60_000, '7d': 7 * 24 * 60 * 60_000 }[range]
  return {
    start: new Date(end - duration).toISOString(),
    end: new Date(end).toISOString(),
  }
}

function formatLatency(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${value.toFixed(value < 10 ? 2 : 1)} ms`
}

function formatRate(value: number) {
  return new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 }).format(value)
}

function formatDate(value?: string | null) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN')
}

function routeKey(row: RouteRow) {
  return `${row.service_name}\u0000${row.method || ''}\u0000${row.route || ''}`
}

function percentileLabel(method?: string) {
  if (method === 'nearest_rank' || method === 'nearest-rank') return '最近秩法'
  if (method === 'linear') return '线性插值'
  return method || '后端未注明'
}

function routeLabel(row: RouteRow) {
  const route = row.route || '未归一化路由'
  return row.method ? `${row.method} ${route}` : route
}

function traceUrl(traceId: string, spanId: string) {
  return `/?view=live_tail&trace_id=${encodeURIComponent(traceId)}&span_id=${encodeURIComponent(spanId)}#live-tail-span-${encodeURIComponent(spanId)}`
}

export default function RouteLatency() {
  const [range, setRange] = useState<RangeWindow>('24h')
  const [service, setService] = useState('')
  const [sort, setSort] = useState<SortKey>('p95')
  const [services, setServices] = useState<string[]>([])
  const [routes, setRoutes] = useState<RouteRow[]>([])
  const [percentileMethod, setPercentileMethod] = useState('后端未注明')
  const [selectedKey, setSelectedKey] = useState('')
  const [selectedTrace, setSelectedTrace] = useState<TraceDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [refreshTick, setRefreshTick] = useState(0)

  useEffect(() => {
    let disposed = false
    const bounds = timeBounds(range)
    const params = new URLSearchParams({ ...bounds, sort })
    if (service) params.set('service', service)
    setLoading(true)
    setError('')
    setSelectedKey('')
    setSelectedTrace(null)
    setDetailError('')
    api<RouteLatencyResponse>(`/route-latency?${params}`)
      .then(result => {
        if (disposed) return
        setServices(result.services)
        setRoutes(result.routes)
        setPercentileMethod(percentileLabel(result.percentile_method))
      })
      .catch(reason => {
        if (!disposed) setError(reason instanceof Error ? reason.message : String(reason))
      })
      .finally(() => { if (!disposed) setLoading(false) })
    return () => { disposed = true }
  }, [range, service, sort, refreshTick])

  const selected = routes.find(route => routeKey(route) === selectedKey) || null

  useEffect(() => {
    const traceId = selected?.slowest_trace_id
    if (!traceId) {
      setSelectedTrace(null)
      setDetailError('')
      return
    }
    let disposed = false
    setSelectedTrace(null)
    setDetailLoading(true)
    setDetailError('')
    api<TraceDetail>(`/traces/${encodeURIComponent(traceId)}`)
      .then(result => { if (!disposed) setSelectedTrace(result) })
      .catch(reason => { if (!disposed) setDetailError(reason instanceof Error ? reason.message : String(reason)) })
      .finally(() => { if (!disposed) setDetailLoading(false) })
    return () => { disposed = true }
  }, [selected?.slowest_trace_id])

  const slowestSpan = selectedTrace?.spans.find(span => span.span_id === selected?.slowest_span_id) || null
  const slowestHref = selected?.slowest_trace_id && selected.slowest_span_id
    ? traceUrl(selected.slowest_trace_id, selected.slowest_span_id)
    : null

  return <section className="route-latency-page" aria-label="路由延迟排行">
    <div className="route-latency-toolbar">
      <label>时间范围<select aria-label="路由排行时间范围" value={range} onChange={event => setRange(event.target.value as RangeWindow)}>{Object.entries(rangeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="route-latency-service"><Server size={14}/><span>服务</span><select aria-label="路由排行服务" value={service} onChange={event => setService(event.target.value)}><option value="">全部服务</option>{services.map(name => <option key={name} value={name}>{name}</option>)}</select></label>
      <label>排序依据<select aria-label="路由排行排序依据" value={sort} onChange={event => setSort(event.target.value as SortKey)}>{Object.entries(sortLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <button className="button secondary small" onClick={() => setRefreshTick(value => value + 1)} disabled={loading}><RefreshCw size={13}/>刷新</button>
    </div>

    {error && <div className="route-latency-error" role="alert">{error}</div>}
    <div className="route-latency-layout">
      <section className="route-latency-table-panel" aria-label="HTTP 路由请求统计">
        <header><div><h2>HTTP 路由</h2><span>{loading ? '读取统计…' : `${routes.length} 条 · 入口 span 耗时分位口径：${percentileMethod}`}</span></div><Clock3 size={16}/></header>
        {loading ? <div className="route-latency-empty"><LoaderCircle className="spin" size={17}/>正在读取路由统计…</div>
          : routes.length ? <div className="route-latency-table-scroll"><table className="route-latency-table">
            <thead><tr><th>路由</th><th>请求量</th><th>错误率</th><th>P50</th><th>P95</th></tr></thead>
            <tbody>{routes.map(row => {
              const selectedRow = routeKey(row) === selectedKey
              const isNormalized = row.route_status ? row.route_status === 'normalized' : Boolean(row.route && !row.route.startsWith('未归一化'))
              return <tr key={routeKey(row)} className={selectedRow ? 'selected' : ''}>
                <td><button className="route-latency-route-button" onClick={() => setSelectedKey(routeKey(row))} aria-pressed={selectedRow}><span>{routeLabel(row)}</span>{!isNormalized && <i>未归一化</i>}<small>{!isNormalized && row.operation_name ? `${row.service_name} · ${row.operation_name}` : row.service_name}</small></button></td>
                <td>{row.request_count.toLocaleString('zh-CN')}</td>
                <td><span className={row.error_count ? 'route-latency-rate has-errors' : 'route-latency-rate'}>{formatRate(row.error_rate)}</span><small>{row.error_count} 个错误</small></td>
                <td>{formatLatency(row.p50_ms)}</td>
                <td className="route-latency-p95">{formatLatency(row.p95_ms)}</td>
              </tr>
            })}</tbody>
          </table></div> : <div className="route-latency-empty"><TriangleAlert size={18}/>{service ? '所选时间范围内没有该服务的 HTTP 路由请求' : '所选时间范围内没有已导入的 HTTP 路由请求'}</div>}
      </section>

      <section className="route-latency-slowest" aria-label="所选路由最慢请求">
        {!selected ? <div className="route-latency-detail-empty"><Clock3 size={20}/><strong>选择一条路由</strong><span>查看这个服务和时间范围内实际最慢的请求及其入口 span。</span></div> : <>
          <header><div><span className="eyebrow">最慢的真实请求</span><h2>{routeLabel(selected)}</h2><small>{selected.service_name}{selected.route_status === 'untemplated' && selected.operation_name ? ` · ${selected.operation_name}` : ''}{selected.route_status === 'untemplated' ? ' · 未归一化' : ''}</small></div><span className="route-latency-detail-p95">P95 {formatLatency(selected.p95_ms)}</span></header>
          <div className="route-latency-detail-stats"><div><span>请求量</span><strong>{selected.request_count.toLocaleString('zh-CN')}</strong></div><div><span>错误率</span><strong className={selected.error_count ? 'has-errors' : ''}>{formatRate(selected.error_rate)}</strong></div><div><span>范围内错误</span><strong>{selected.error_count.toLocaleString('zh-CN')}</strong></div></div>
          {detailError ? <div className="route-latency-error" role="alert">无法读取最慢请求的 span 详情：{detailError}</div>
            : detailLoading ? <div className="route-latency-empty"><LoaderCircle className="spin" size={16}/>正在读取最慢请求…</div>
              : selected.slowest_trace_id ? <div className="route-latency-slowest-request">
                <span>服务入口 span</span>
                {slowestSpan ? <><strong>{slowestSpan.service} · {slowestSpan.name || slowestSpan.span_id}</strong><div className="route-latency-request-meta">{slowestSpan.error ? '错误请求' : '正常请求'}<i>·</i>{formatLatency((slowestSpan.end_time_unix_nano - slowestSpan.start_time_unix_nano) / 1_000_000)}<i>·</i>{formatDate(new Date(slowestSpan.start_time_unix_nano / 1_000_000).toISOString())}</div></>
                  : <div className="route-latency-request-meta">{formatDate(selected.slowest_started_at)} · span {selected.slowest_span_id || '未知'}</div>}
                <code>{selected.slowest_trace_id}</code>
                {slowestHref && <a className="route-latency-timeline-link" href={slowestHref}>打开该请求的 Trace 时间线 <ArrowUpRight size={13}/></a>}
              </div> : <div className="route-latency-empty">此路由没有可定位的真实请求</div>}
        </>}
      </section>
    </div>
  </section>
}
