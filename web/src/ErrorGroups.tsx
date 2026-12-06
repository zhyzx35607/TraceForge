import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowUpRight, Bug, Clock3, LoaderCircle, RefreshCw, Search, Server, TriangleAlert } from 'lucide-react'
import { api } from './api'
import './error-groups.css'

type ErrorGroup = {
  id: string
  exception_type: string
  message: string
  count: number
  first_seen: string
  last_seen: string
  services: string[]
  representative: { trace_id: string; span_id: string; service: string; time: string }
}

type ErrorTrace = {
  trace_id: string
  span_id: string
  service: string
  time: string
  exception_type: string
  message: string
  span_count: number
}

type ErrorGroupSummary = {
  groups: ErrorGroup[]
  unclassified_failures: {
    count: number
    first_seen: string | null
    last_seen: string | null
    services: string[]
    representative: ErrorGroup['representative'] | null
  }
}

type ErrorGroupDetails = { group: ErrorGroup | null; traces: ErrorTrace[] }
type RangeWindow = '15m' | '1h' | '24h' | '7d' | 'all'

const rangeLabels: Record<RangeWindow, string> = {
  '15m': '最近 15 分钟',
  '1h': '最近 1 小时',
  '24h': '最近 24 小时',
  '7d': '最近 7 天',
  all: '全部时间',
}

function formatDate(value?: string | null) {
  if (!value) return '—'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString('zh-CN')
}

function filterParams(range: RangeWindow, service: string, keyword: string) {
  const params = new URLSearchParams()
  if (range !== 'all') {
    const end = Date.now() / 1000
    const duration = { '15m': 15 * 60, '1h': 60 * 60, '24h': 24 * 60 * 60, '7d': 7 * 24 * 60 * 60 }[range]
    params.set('after', String(end - duration))
    params.set('before', String(end))
  }
  if (service.trim()) params.set('service', service.trim())
  if (keyword.trim()) params.set('keyword', keyword.trim())
  return params
}

function errorSpanUrl(trace: ErrorTrace | ErrorGroup['representative']) {
  const traceId = encodeURIComponent(trace.trace_id)
  const spanId = encodeURIComponent(trace.span_id)
  return `/?view=live_tail&trace_id=${traceId}&span_id=${spanId}#live-tail-span-${spanId}`
}

export default function ErrorGroups() {
  const [range, setRange] = useState<RangeWindow>('24h')
  const [service, setService] = useState('')
  const [keyword, setKeyword] = useState('')
  const [summary, setSummary] = useState<ErrorGroupSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refreshTick, setRefreshTick] = useState(0)
  const [selected, setSelected] = useState<{ id: string; title: string; group: ErrorGroup | null } | null>(null)
  const [details, setDetails] = useState<ErrorGroupDetails | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')

  useEffect(() => {
    let disposed = false
    const timer = window.setTimeout(() => {
      const params = filterParams(range, service, keyword)
      setLoading(true)
      api<ErrorGroupSummary>(`/error-groups?${params}`).then(result => {
        if (!disposed) { setSummary(result); setError('') }
      }).catch(reason => {
        if (!disposed) setError(reason instanceof Error ? reason.message : String(reason))
      }).finally(() => { if (!disposed) setLoading(false) })
    }, 180)
    return () => { disposed = true; window.clearTimeout(timer) }
  }, [range, service, keyword, refreshTick])

  useEffect(() => {
    if (!selected) { setDetails(null); setDetailError(''); return }
    let disposed = false
    const endpoint = selected.id === 'unclassified' ? '/error-groups/unclassified' : `/error-groups/${encodeURIComponent(selected.id)}`
    const params = filterParams(range, service, keyword)
    const path = params.size ? `${endpoint}?${params}` : endpoint
    setDetailLoading(true)
    setDetailError('')
    setDetails(null)
    api<ErrorGroupDetails>(path).then(result => {
      if (!disposed) setDetails(result)
    }).catch(reason => {
      if (!disposed) setDetailError(reason instanceof Error ? reason.message : String(reason))
    }).finally(() => { if (!disposed) setDetailLoading(false) })
    return () => { disposed = true }
  }, [selected, range, service, keyword])

  const groups = summary?.groups || []
  const unclassified = summary?.unclassified_failures

  return <section className="error-groups-page" aria-label="错误聚合">
    <div className="error-groups-toolbar">
      <label>时间范围<select aria-label="错误聚合时间范围" value={range} onChange={event => setRange(event.target.value as RangeWindow)}>{Object.entries(rangeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="error-groups-filter"><Server size={14}/><input aria-label="按服务筛选" value={service} onChange={event => setService(event.target.value)} placeholder="全部服务"/></label>
      <label className="error-groups-filter"><Search size={14}/><input aria-label="搜索异常类型或消息" value={keyword} onChange={event => setKeyword(event.target.value)} placeholder="异常类型或错误消息"/></label>
      <button className="button secondary small" onClick={() => setRefreshTick(value => value + 1)}><RefreshCw size={13}/>刷新</button>
    </div>

    {error && <div className="error-groups-error" role="alert">{error}</div>}
    <div className={`error-groups-layout ${selected ? 'has-selection' : ''}`}>
      <section className="error-groups-list" aria-label="错误分组列表">
        <header><div><h2>异常分组</h2><span>{loading ? '正在查询…' : `${groups.length} 类异常 · ${rangeLabels[range]}`}</span></div><Bug size={16}/></header>
        {loading && !summary ? <div className="error-groups-empty"><LoaderCircle className="spin" size={17}/>正在读取错误记录…</div>
          : groups.length || (unclassified?.count || 0) > 0 ? <div className="error-groups-items">
            {groups.map(group => <button type="button" className={`error-group-card ${selected?.id === group.id ? 'selected' : ''}`} key={group.id} onClick={() => setSelected({ id: group.id, title: `${group.exception_type} · ${group.count} 次`, group })} aria-pressed={selected?.id === group.id}>
              <span className="error-group-card-top"><strong>{group.exception_type || '未知异常'}</strong><span>{group.count.toLocaleString('zh-CN')} 次</span></span>
              <span className="error-group-message">{group.message || '未记录错误消息'}</span>
              <span className="error-group-services">{group.services.join(' · ') || '未知服务'}</span>
              <span className="error-group-times"><span>首次 {formatDate(group.first_seen)}</span><span>最近 {formatDate(group.last_seen)}</span></span>
              <span className="error-group-representative">代表错误 · {group.representative.service} · {formatDate(group.representative.time)}</span>
            </button>)}
            {(unclassified?.count || 0) > 0 && <button type="button" className={`error-group-card error-group-unclassified ${selected?.id === 'unclassified' ? 'selected' : ''}`} onClick={() => setSelected({ id: 'unclassified', title: `未记录异常内容 · ${unclassified?.count || 0} 次`, group: null })} aria-pressed={selected?.id === 'unclassified'}>
              <span className="error-group-card-top"><strong><TriangleAlert size={14}/>未记录异常内容</strong><span>{unclassified?.count.toLocaleString('zh-CN')} 次</span></span>
              <span className="error-group-message">失败状态存在，但没有异常类型或消息。</span>
              <span className="error-group-services">{unclassified?.services.join(' · ') || '未知服务'}</span>
              <span className="error-group-times"><span>首次 {formatDate(unclassified?.first_seen)}</span><span>最近 {formatDate(unclassified?.last_seen)}</span></span>
              {unclassified?.representative && <span className="error-group-representative">代表请求 · {unclassified.representative.service} · {formatDate(unclassified.representative.time)}</span>}
            </button>}
          </div> : <div className="error-groups-empty"><Bug size={20}/>{loading ? '正在查询错误记录…' : '当前时间范围没有失败请求'}</div>}
      </section>

      <section className="error-groups-detail" aria-label="错误分组详情">
        {!selected ? <div className="error-groups-detail-empty"><Bug size={20}/><strong>选择一个异常分组</strong><span>查看对应的真实 trace 与错误 span。</span></div>
          : <>
            <header><div><span className="eyebrow">ERROR GROUP</span><h2>{selected.title}</h2></div><button className="error-groups-back" onClick={() => setSelected(null)} aria-label="返回错误分组"><ArrowLeft size={15}/></button></header>
            {selected.group && <div className="error-groups-original"><span>代表性原始错误</span><strong>{selected.group.exception_type}</strong><p>{selected.group.message}</p></div>}
            {detailError ? <div className="error-groups-error" role="alert">{detailError}</div>
              : detailLoading ? <div className="error-groups-empty"><LoaderCircle className="spin" size={17}/>正在读取真实 trace…</div>
                : details?.traces.length ? <>
                  <div className="error-groups-trace-heading"><strong>相关失败请求</strong><span>{details.traces.length.toLocaleString('zh-CN')} 条</span></div>
                  <div className="error-groups-traces">{details.traces.map((trace, index) => <article className="error-groups-trace" key={`${trace.trace_id}-${trace.span_id}-${index}`}>
                    <div className="error-groups-trace-meta"><span>{trace.service}</span><time>{formatDate(trace.time)}</time></div>
                    <strong>{trace.exception_type || '失败请求'}</strong>
                    <p>{trace.message || '没有记录异常消息'}</p>
                    <div className="error-groups-trace-footer"><code>{trace.trace_id}</code><span>{trace.span_count} 个 span</span><a href={errorSpanUrl(trace)} aria-label={`打开 ${trace.trace_id} 的错误 span ${trace.span_id}`}>查看错误 span <ArrowUpRight size={12}/></a></div>
                  </article>)}</div>
                </> : <div className="error-groups-empty"><Clock3 size={17}/>{detailLoading ? '正在读取真实 trace…' : '此分组当前没有匹配的 trace'}</div>}
          </>}
      </section>
    </div>
  </section>
}
