import { useEffect, useId, useRef, useState } from 'react'
import { Download, LoaderCircle, RotateCcw, Search, ZoomIn, ZoomOut } from 'lucide-react'
import { api, downloadTraceFlamegraph } from './api'
import './trace-flamegraph.css'

type FlamegraphSpan = {
  span_id: string
  parent_span_id: string | null
  name: string
  service: string
  start_offset_ms: number
  duration_ms: number
  exclusive_ms: number
  depth: number
  row: number
  call_count: number
  raw: unknown
  detail_url: string
}

type FlamegraphData = {
  trace_id: string
  total_duration_ms: number
  span_count: number
  row_count: number
  rows: FlamegraphSpan[]
  groups: Array<{
    service: string
    name: string
    call_count: number
    total_duration_ms: number
    exclusive_ms: number
    span_ids: string[]
  }>
}

const COLORS = ['#58b8a7', '#729ee0', '#d2a35c', '#aa8bd5', '#d78386', '#65b9cc']
const CHART_WIDTH = 1000
const ROW_HEIGHT = 28
const AXIS_HEIGHT = 32

function duration(value: number) {
  return `${value.toLocaleString('zh-CN', { maximumFractionDigits: 3 })} ms`
}

export default function TraceFlamegraph({ traceId }: { traceId: string }) {
  const section = useRef<HTMLElement>(null)
  const clipPrefix = useId().replace(/:/g, '')
  const [data, setData] = useState<FlamegraphData | null>(null)
  const [failure, setFailure] = useState<{ traceId: string; message: string } | null>(null)
  const [query, setQuery] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [range, setRange] = useState({ start: 0, end: 1 })
  const [exportingTraceId, setExportingTraceId] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    setData(null)
    setFailure(null)
    setQuery('')
    setSelectedId('')
    setRange({ start: 0, end: 1 })
    section.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
    api<FlamegraphData>(`/traces/${encodeURIComponent(traceId)}/flamegraph`)
      .then(result => {
        if (!active) return
        setData(result)
        setRange({ start: 0, end: Math.max(result.total_duration_ms, 0.001) })
        setSelectedId(result.rows[0]?.span_id || '')
      })
      .catch(reason => { if (active) setFailure({ traceId, message: reason instanceof Error ? reason.message : String(reason) }) })
    return () => { active = false }
  }, [traceId])

  const currentData = data?.trace_id === traceId ? data : null
  const error = failure?.traceId === traceId ? failure.message : ''
  const exporting = exportingTraceId === traceId
  const total = Math.max(currentData?.total_duration_ms || 0, 0.001)
  const windowDuration = range.end - range.start
  const search = query.trim().toLocaleLowerCase()
  const matches = currentData?.rows.filter(span => `${span.service} ${span.name} ${span.span_id}`.toLocaleLowerCase().includes(search)) || []
  const matchedIds = new Set(matches.map(span => span.span_id))
  const selected = currentData?.rows.find(span => span.span_id === selectedId)
  const byId = new Map(currentData?.rows.map(span => [span.span_id, span]))
  const services = [...new Set(currentData?.rows.map(span => span.service))].sort()
  const colors = new Map(services.map((service, index) => [service, COLORS[index % COLORS.length]]))
  const visibleRows = currentData?.rows.filter(span => span.start_offset_ms + span.duration_ms >= range.start && span.start_offset_ms <= range.end) || []
  const chartHeight = AXIS_HEIGHT + (currentData?.row_count || 0) * ROW_HEIGHT + 8
  const groups = currentData?.groups.filter(group => `${group.service} ${group.name}`.toLocaleLowerCase().includes(search)) || []

  function focusSpan(span: FlamegraphSpan) {
    setSelectedId(span.span_id)
    const width = Math.min(total, Math.max(span.duration_ms * 1.16, total / 256))
    const start = Math.max(0, Math.min(total - width, span.start_offset_ms + span.duration_ms / 2 - width / 2))
    setRange({ start, end: start + width })
  }

  function zoom(factor: number) {
    const width = Math.min(total, Math.max(total / 256, windowDuration * factor))
    const start = Math.max(0, Math.min(total - width, (range.start + range.end - width) / 2))
    setRange({ start, end: start + width })
  }

  async function exportSvg() {
    setFailure(null)
    setExportingTraceId(traceId)
    try { await downloadTraceFlamegraph(traceId) }
    catch (reason) { setFailure({ traceId, message: reason instanceof Error ? reason.message : String(reason) }) }
    finally { setExportingTraceId(current => current === traceId ? null : current) }
  }

  return <section ref={section} className="trace-flamegraph" aria-label="追踪火焰图">
    <header className="flamegraph-heading">
      <div><h3>追踪火焰图</h3><span>{currentData ? `${currentData.span_count} 个跨度 · 追踪总耗时 ${duration(currentData.total_duration_ms)}` : '正在读取追踪跨度…'}</span></div>
      <button className="button secondary small" disabled={!currentData || !currentData.rows.length || exporting} onClick={() => void exportSvg()}>{exporting ? <LoaderCircle size={13} className="spin"/> : <Download size={13}/>}导出 SVG</button>
    </header>
    {error && <p className="flamegraph-error" role="alert">{error}</p>}
    {!currentData && !error && <p className="flamegraph-status" role="status"><LoaderCircle size={14} className="spin"/>正在生成火焰图…</p>}
    {currentData && !currentData.rows.length && <p className="flamegraph-status">本次追踪暂无跨度。</p>}
    {currentData && currentData.rows.length > 0 && <>
      <div className="flamegraph-controls">
        <label className="flamegraph-search"><Search size={14}/><input aria-label="搜索跨度" placeholder="搜索跨度、服务或 ID" value={query} onChange={event => setQuery(event.target.value)}/></label>
        <div className="flamegraph-zoom">
          <button className="button secondary small" aria-label="放大" disabled={windowDuration <= total / 256} onClick={() => zoom(0.5)}><ZoomIn size={13}/></button>
          <button className="button secondary small" aria-label="缩小" disabled={windowDuration >= total} onClick={() => zoom(2)}><ZoomOut size={13}/></button>
          <button className="button secondary small" onClick={() => setRange({ start: 0, end: total })}><RotateCcw size={12}/>重置缩放</button>
          <button className="button secondary small" disabled={!selected} onClick={() => selected && focusSpan(selected)}>缩放到选中跨度</button>
        </div>
      </div>
      {search && <div className="flamegraph-matches" aria-live="polite"><span>找到 {matches.length} 个跨度</span><div>{matches.map(span => <button key={span.span_id} className="flamegraph-match" title={`${span.service} · ${span.name}`} aria-label={`定位跨度 ${span.name}`} onClick={() => focusSpan(span)}><span>{span.service} · {span.name}</span><strong>{duration(span.duration_ms)}</strong></button>)}</div></div>}
      <div className="flamegraph-position"><label htmlFor={`${clipPrefix}-position`}>时间位置</label><input id={`${clipPrefix}-position`} aria-label="时间位置" type="range" min={0} max={Math.max(0, total - windowDuration)} step={total / 10000} value={range.start} disabled={windowDuration >= total} onChange={event => { const start = Number(event.target.value); setRange({ start, end: start + windowDuration }) }}/><output>{duration(range.start)} – {duration(range.end)}</output></div>
      <div className="flamegraph-chart-scroll">
        <svg className="flamegraph-chart" viewBox={`0 0 ${CHART_WIDTH} ${chartHeight}`} role="img" aria-label="跨度时间火焰图" data-range-start={range.start} data-range-end={range.end}>
          {[0, 0.25, 0.5, 0.75, 1].map(tick => <g key={tick}><line x1={tick * CHART_WIDTH} y1={AXIS_HEIGHT - 8} x2={tick * CHART_WIDTH} y2={chartHeight} stroke="#233843"/><text x={tick * CHART_WIDTH + (tick === 1 ? -5 : 5)} y={17} textAnchor={tick === 1 ? 'end' : 'start'} className="flamegraph-tick">{duration(range.start + tick * windowDuration)}</text></g>)}
          {visibleRows.map(span => {
            const parent = span.parent_span_id ? byId.get(span.parent_span_id) : undefined
            const x = (span.start_offset_ms - range.start) / windowDuration * CHART_WIDTH
            return parent && x >= 0 && x <= CHART_WIDTH ? <line key={`parent-${span.span_id}`} x1={x} x2={x} y1={AXIS_HEIGHT + parent.row * ROW_HEIGHT + 23} y2={AXIS_HEIGHT + span.row * ROW_HEIGHT} className="flamegraph-parent-line"/> : null
          })}
          {visibleRows.map((span, index) => {
            const x = Math.max(0, (span.start_offset_ms - range.start) / windowDuration * CHART_WIDTH)
            const end = Math.min(CHART_WIDTH, (span.start_offset_ms + span.duration_ms - range.start) / windowDuration * CHART_WIDTH)
            const width = Math.max(2, end - x)
            const y = AXIS_HEIGHT + span.row * ROW_HEIGHT
            const characters = Math.floor((width - 10) / 7)
            const label = span.name.length > characters ? `${span.name.slice(0, Math.max(0, characters - 1))}…` : span.name
            const active = selectedId === span.span_id
            const clipId = `${clipPrefix}-span-${index}`
            return <g key={span.span_id} role="button" tabIndex={0} aria-label={`${span.service} · ${span.name}，总耗时 ${duration(span.duration_ms)}，独占耗时 ${duration(span.exclusive_ms)}，层级 ${span.depth}`} aria-pressed={active} data-span-id={span.span_id} data-parent-span-id={span.parent_span_id || ''} data-depth={span.depth} data-row={span.row} className={`flamegraph-block${active ? ' selected' : ''}${search && !matchedIds.has(span.span_id) ? ' dimmed' : ''}`} onClick={() => setSelectedId(span.span_id)} onDoubleClick={() => focusSpan(span)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelectedId(span.span_id) } }}>
              <title>{`${span.service} · ${span.name}\n总耗时 ${duration(span.duration_ms)} · 独占耗时 ${duration(span.exclusive_ms)} · 调用 ${span.call_count} 次\n父跨度 ${span.parent_span_id || '根跨度'} · 层级 ${span.depth}`}</title>
              <rect x={x} y={y} width={width} height={23} rx={3} fill={colors.get(span.service)}/>
              <clipPath id={clipId}><rect x={x + 3} y={y} width={Math.max(0, width - 6)} height={23}/></clipPath>
              {characters >= 3 && <text x={x + 6} y={y + 15} clipPath={`url(#${clipId})`} className="flamegraph-block-label">{label}</text>}
            </g>
          })}
        </svg>
      </div>
      <div className="flamegraph-legend">{services.map(service => <span key={service}><i style={{ background: colors.get(service) }}/>{service}</span>)}<span className="flamegraph-hint">点击查看详情 · 双击缩放</span></div>
      {selected && <section className="flamegraph-span-detail" data-testid="flamegraph-span-detail" aria-label="选中跨度详情">
        <div className="flamegraph-detail-heading"><h4 title={selected.name}>{selected.name}</h4><a className="link-button" href={selected.detail_url}>查看原始跨度详情</a></div>
        <dl><div><dt>服务</dt><dd>{selected.service}</dd></div><div><dt>总耗时</dt><dd>{duration(selected.duration_ms)}</dd></div><div><dt>独占耗时</dt><dd>{duration(selected.exclusive_ms)}</dd></div><div><dt>调用次数</dt><dd>{selected.call_count}</dd></div><div><dt>起始偏移</dt><dd>{duration(selected.start_offset_ms)}</dd></div><div><dt>父子层级</dt><dd>{selected.depth}</dd></div></dl>
        <div className="flamegraph-span-ids"><code>跨度 {selected.span_id}</code><span>父跨度 {selected.parent_span_id || '根跨度'}</span>{selected.parent_span_id && byId.has(selected.parent_span_id) && <button className="link-button" onClick={() => focusSpan(byId.get(selected.parent_span_id!)!)}>定位父跨度</button>}</div>
        <details><summary>原始跨度 JSON</summary><pre>{JSON.stringify(selected.raw, null, 2)}</pre></details>
      </section>}
      <div className="flamegraph-group-table"><table><caption>按服务和跨度名称汇总</caption><thead><tr><th>跨度名称 / 服务</th><th>总耗时</th><th>独占耗时</th><th>调用次数</th></tr></thead><tbody>{groups.map(group => <tr key={`${group.service}\0${group.name}`}><td><button className="flamegraph-group-name" title={group.name} onClick={() => { const span = byId.get(group.span_ids[0]); if (span) focusSpan(span) }}>{group.name}</button><span title={group.service}>{group.service}</span></td><td>{duration(group.total_duration_ms)}</td><td>{duration(group.exclusive_ms)}</td><td>{group.call_count}</td></tr>)}</tbody></table></div>
    </>}
  </section>
}
