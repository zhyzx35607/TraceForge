import { useEffect, useMemo, useState } from 'react'
import { Bookmark, ChevronDown, ChevronRight, Download, LoaderCircle } from 'lucide-react'
import { TOKEN_KEY } from './api'
import type { ServiceTraceSpan } from './types'
import './trace-waterfall.css'

type TraceWaterfallProps = {
  traceId: string
  spans: ServiceTraceSpan[]
  title?: string
  idPrefix?: string
  selectedSpanId?: string | null
  readOnly?: boolean
  savingSpan?: string
  onToggleBookmark?: (span: ServiceTraceSpan) => void
  onNoteChange?: (spanId: string, note: string) => void
  onSaveAnnotation?: (span: ServiceTraceSpan) => void
}

type WaterfallRow = ServiceTraceSpan & { depth: number; hasChildren: boolean }

const LABEL_WIDTH = 330
const IMAGE_WIDTH = 1440
const ROW_HEIGHT = 42
const HEADER_HEIGHT = 104
const FOOTER_HEIGHT = 28

function durationMs(span: ServiceTraceSpan) {
  return Math.max(0, span.end_time_unix_nano - span.start_time_unix_nano) / 1_000_000
}

function visibleRows(spans: ServiceTraceSpan[], collapsed: Set<string>): WaterfallRow[] {
  const byParent = new Map<string | null, ServiceTraceSpan[]>()
  const known = new Set(spans.map(span => span.span_id))
  for (const span of spans) {
    const parent = span.parent_span_id && known.has(span.parent_span_id) ? span.parent_span_id : null
    const children = byParent.get(parent) || []
    children.push(span)
    byParent.set(parent, children)
  }
  for (const children of byParent.values()) children.sort((a, b) => a.start_time_unix_nano - b.start_time_unix_nano || a.span_id.localeCompare(b.span_id))

  const result: WaterfallRow[] = []
  const visited = new Set<ServiceTraceSpan>()
  const visit = (roots: ServiceTraceSpan[]) => {
    const stack = roots.slice().reverse().map(span => ({ span, depth: 0, visible: true }))
    while (stack.length) {
      const current = stack.pop()!
      if (visited.has(current.span)) continue
      visited.add(current.span)

      const children = byParent.get(current.span.span_id) || []
      if (current.visible) result.push({ ...current.span, depth: current.depth, hasChildren: children.length > 0 })
      const showChildren = current.visible && !collapsed.has(current.span.span_id)
      for (let index = children.length - 1; index >= 0; index -= 1) {
        const child = children[index]!
        if (!visited.has(child)) stack.push({ span: child, depth: current.depth + 1, visible: showChildren })
      }
    }
  }

  visit(byParent.get(null) || [])
  // A malformed trace can contain a parent cycle with no root. Start each
  // remaining component once so its spans remain visible without recursion.
  for (const span of spans) {
    if (!visited.has(span)) visit([span])
  }
  return result
}

function text(value: CanvasRenderingContext2D, content: string, x: number, y: number, color = '#d8e7ec', size = 15) {
  value.fillStyle = color
  value.font = `${size}px "IBM Plex Mono", monospace`
  value.fillText(content, x, y)
}

function drawWaterfall(canvas: HTMLCanvasElement, traceId: string, rows: WaterfallRow[], allSpans: ServiceTraceSpan[], title?: string) {
  const starts = allSpans.map(span => span.start_time_unix_nano)
  const ends = allSpans.map(span => span.end_time_unix_nano)
  const first = Math.min(...starts)
  const last = Math.max(...ends)
  const total = Math.max(1, last - first)
  const height = HEADER_HEIGHT + rows.length * ROW_HEIGHT + FOOTER_HEIGHT
  const scale = Math.min(2, window.devicePixelRatio || 1)
  canvas.width = IMAGE_WIDTH * scale
  canvas.height = height * scale
  canvas.style.width = `${IMAGE_WIDTH}px`
  canvas.style.height = `${height}px`
  const context = canvas.getContext('2d')
  if (!context) throw new Error('当前浏览器不支持图片导出。')
  context.scale(scale, scale)
  context.fillStyle = '#0d151d'
  context.fillRect(0, 0, IMAGE_WIDTH, height)
  context.fillStyle = '#172630'
  context.fillRect(0, 0, IMAGE_WIDTH, HEADER_HEIGHT)
  text(context, title || 'TraceForge 链路瀑布图', 24, 31, '#8ee2d4', 20)
  text(context, `Trace ${traceId}`, 24, 59, '#d8e7ec', 15)
  text(context, `${allSpans.length} 个 span · ${durationMs({ ...allSpans[0], start_time_unix_nano: first, end_time_unix_nano: last }) .toFixed(2)} ms`, 24, 84, '#8da8b3', 12)

  const timelineWidth = IMAGE_WIDTH - LABEL_WIDTH - 28
  const timelineStart = LABEL_WIDTH
  const yStart = HEADER_HEIGHT
  const ticks = [0, 0.25, 0.5, 0.75, 1]
  for (const tick of ticks) {
    const x = timelineStart + timelineWidth * tick
    context.strokeStyle = '#2a414d'
    context.lineWidth = 1
    context.beginPath()
    context.moveTo(x, yStart)
    context.lineTo(x, height - FOOTER_HEIGHT)
    context.stroke()
    context.textAlign = tick === 1 ? 'right' : 'left'
    text(context, `+${((total * tick) / 1_000_000).toFixed(2)} ms`, x + (tick === 1 ? -4 : 4), yStart - 8, '#7595a0', 11)
    context.textAlign = 'left'
  }
  rows.forEach((span, index) => {
    const y = yStart + index * ROW_HEIGHT
    if (index % 2 === 0) {
      context.fillStyle = '#101d26'
      context.fillRect(0, y, IMAGE_WIDTH, ROW_HEIGHT)
    }
    const indent = 18 + span.depth * 18
    text(context, `${span.service} · ${span.name || span.span_id}`, indent, y + 18, '#d8e7ec', 12)
    text(context, `父 ${span.parent_span_id || '根'} · ${durationMs(span).toFixed(2)} ms`, indent, y + 34, '#7895a1', 10)
    if (span.hasChildren) {
      context.strokeStyle = '#42636f'
      context.lineWidth = 1
      context.beginPath()
      context.moveTo(indent - 9, y + 5)
      context.lineTo(indent - 9, y + ROW_HEIGHT - 5)
      context.stroke()
    }
    const x = timelineStart + ((span.start_time_unix_nano - first) / total) * timelineWidth
    const width = Math.max(4, (durationMs(span) * 1_000_000 / total) * timelineWidth)
    context.fillStyle = span.error ? '#d87579' : '#55b9af'
    context.fillRect(x, y + 11, width, 16)
    if (span.parent_span_id) {
      context.strokeStyle = '#567887'
      context.lineWidth = 1
      context.beginPath()
      context.moveTo(timelineStart + ((span.start_time_unix_nano - first) / total) * timelineWidth, y + 3)
      context.lineTo(timelineStart + ((span.start_time_unix_nano - first) / total) * timelineWidth, y + 10)
      context.stroke()
    }
  })
  text(context, '时间轴以 Trace 起始时间为 0，所有耗时单位为毫秒', 24, height - 10, '#66828f', 11)
}

function downloadBlob(blob: Blob, traceId: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `traceforge-${traceId}-waterfall.png`
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function fallbackWaterfall(traceId: string, collapsed: Set<string>) {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const query = new URLSearchParams()
  collapsed.forEach(spanId => query.append('collapsed', spanId))
  const suffix = query.size ? `?${query}` : ''
  const response = await fetch(`/api/traces/${encodeURIComponent(traceId)}/waterfall.png${suffix}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (!response.ok) throw new Error(`图片导出失败（HTTP ${response.status}）。`)
  downloadBlob(await response.blob(), traceId)
}

export default function TraceWaterfall({ traceId, spans, title, idPrefix = 'trace-waterfall', selectedSpanId, readOnly = false, savingSpan = '', onToggleBookmark, onNoteChange, onSaveAnnotation }: TraceWaterfallProps) {
  const spanIds = useMemo(() => spans.map(span => span.span_id), [spans])
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [noteOpen, setNoteOpen] = useState<Set<string>>(new Set())
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState('')
  const rows = useMemo(() => visibleRows(spans, collapsed), [spans, collapsed])
  const children = useMemo(() => new Set(spans.filter(span => span.parent_span_id).map(span => span.parent_span_id as string)), [spans])

  useEffect(() => {
    setCollapsed(current => new Set([...current].filter(id => spanIds.includes(id))))
    setNoteOpen(current => new Set([...current].filter(id => spanIds.includes(id))))
  }, [spanIds])

  useEffect(() => {
    if (!selectedSpanId) return
    const byId = new Map(spans.map(span => [span.span_id, span]))
    const ancestors = new Set<string>()
    let current = byId.get(selectedSpanId)
    while (current?.parent_span_id && byId.has(current.parent_span_id) && !ancestors.has(current.parent_span_id)) {
      ancestors.add(current.parent_span_id)
      current = byId.get(current.parent_span_id)
    }
    if (ancestors.size) setCollapsed(previous => new Set([...previous].filter(id => !ancestors.has(id))))
  }, [selectedSpanId, spans])

  useEffect(() => {
    if (!selectedSpanId) return
    const row = document.getElementById(`${idPrefix}-span-${selectedSpanId}`)
    if (row && typeof row.scrollIntoView === 'function') {
      window.requestAnimationFrame?.(() => row.scrollIntoView({ block: 'center', behavior: 'smooth' }))
    }
  }, [idPrefix, selectedSpanId, rows])

  function toggle(spanId: string) {
    setCollapsed(current => {
      const next = new Set(current)
      if (next.has(spanId)) next.delete(spanId)
      else next.add(spanId)
      return next
    })
  }

  async function exportPng() {
    if (!spans.length) return
    setExporting(true)
    setError('')
    try {
      const canvas = document.createElement('canvas')
      drawWaterfall(canvas, traceId, rows, spans, title)
      await new Promise<void>((resolve, reject) => canvas.toBlob(blob => {
        if (!blob) reject(new Error('浏览器无法生成 PNG。'))
        else {
          downloadBlob(blob, traceId)
          resolve()
        }
      }, 'image/png'))
    } catch (reason) {
      try {
        await fallbackWaterfall(traceId, collapsed)
      } catch (fallbackError) {
        setError(fallbackError instanceof Error ? fallbackError.message : reason instanceof Error ? reason.message : String(reason))
      }
    } finally {
      setExporting(false)
    }
  }

  return <section className="trace-waterfall" aria-label="链路瀑布图">
    <header className="trace-waterfall-heading">
      <div><strong>链路瀑布图</strong><span>{rows.length}/{spans.length} 个可见 span · 可收起父调用</span></div>
      <button className="button secondary small" onClick={() => void exportPng()} disabled={exporting || !spans.length} aria-label="导出瀑布图 PNG">
        {exporting ? <LoaderCircle size={13} className="spin"/> : <Download size={13}/>} {exporting ? '正在导出…' : '导出瀑布图 PNG'}
      </button>
    </header>
    <div className="trace-waterfall-rows">
      {rows.length ? rows.map(span => <div id={`${idPrefix}-span-${span.span_id}`} className={`trace-waterfall-row${selectedSpanId === span.span_id ? ' selected' : ''}`} key={span.span_id} style={{ paddingLeft: `${span.depth * 17 + 8}px` }}>
        {span.hasChildren && children.has(span.span_id) ? <button type="button" className="trace-waterfall-toggle" aria-label={`${collapsed.has(span.span_id) ? '展开' : '收起'} ${span.name || span.span_id}`} aria-expanded={!collapsed.has(span.span_id)} onClick={() => toggle(span.span_id)}>{collapsed.has(span.span_id) ? <ChevronRight size={13}/> : <ChevronDown size={13}/>}</button> : <span className="trace-waterfall-toggle-placeholder"/>}
        <div className="trace-waterfall-label"><strong>{span.service} · {span.name || span.span_id}</strong><span>耗时 {durationMs(span).toFixed(2)} ms · 父 {span.parent_span_id || '根'}</span></div>
        <span className={`trace-waterfall-status ${span.error ? 'error' : ''}`}>{span.error ? 'ERROR' : 'OK'}</span>
        {!readOnly && <>
          <button type="button" className={`trace-waterfall-bookmark${span.bookmarked ? ' bookmarked' : ''}`} aria-label={`${span.bookmarked ? '取消' : '添加'} ${span.name || span.span_id}收藏`} aria-pressed={!!span.bookmarked} onClick={() => onToggleBookmark?.(span)}><Bookmark size={12}/>{span.bookmarked ? '已收藏' : '收藏'}</button>
          <button type="button" className="trace-waterfall-note-toggle" aria-label={`${noteOpen.has(span.span_id) ? '关闭' : span.note ? '编辑' : '添加'} ${span.name || span.span_id}备注`} aria-expanded={noteOpen.has(span.span_id)} onClick={() => setNoteOpen(current => {
            const next = new Set(current)
            if (next.has(span.span_id)) next.delete(span.span_id)
            else next.add(span.span_id)
            return next
          })}>{span.note ? '编辑备注' : '备注'}</button>
        </>}
        {!readOnly && noteOpen.has(span.span_id) && <div className="trace-waterfall-note-editor">
          <label htmlFor={`trace-waterfall-note-${span.span_id}`}>排查备注</label>
          <textarea id={`trace-waterfall-note-${span.span_id}`} aria-label={`${span.name || span.span_id}备注内容`} rows={2} maxLength={500} value={span.note || ''} onChange={event => onNoteChange?.(span.span_id, event.target.value)} placeholder="记录需要继续排查的线索…"/>
          <button type="button" className="trace-waterfall-save-note" disabled={!onSaveAnnotation || savingSpan === `${span.trace_id}/${span.span_id}`} onClick={() => onSaveAnnotation?.(span)}>{savingSpan === `${span.trace_id}/${span.span_id}` ? '正在保存…' : '保存备注'}</button>
        </div>}
      </div>) : <p className="trace-waterfall-empty">当前链路没有可展示的 span。</p>}
    </div>
    {error && <p className="trace-waterfall-error" role="alert">{error}</p>}
  </section>
}

