import { useEffect, useMemo, useState } from 'react'
import { ArrowUp, Bookmark, ChevronDown, ChevronRight, Download, LoaderCircle, Search, ZoomIn, ZoomOut } from 'lucide-react'
import { api, TOKEN_KEY } from './api'
import type { ServiceTraceSpan, SpanNote, TraceWaterfallProjection } from './types'
import './trace-waterfall.css'

type TraceWaterfallProps = {
  traceId: string
  spans: ServiceTraceSpan[]
  waterfall?: TraceWaterfallProjection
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
type SpanDetail = ServiceTraceSpan & {
  attributes?: unknown
  http_request?: Record<string, unknown> | null
  http_response?: Record<string, unknown> | null
  events?: Array<{ name?: string; time_unix_nano?: number; attributes?: unknown }>
}
type ParallelInterval = { start: number; end: number; spanIds?: string[] }

const LABEL_WIDTH = 330
const IMAGE_WIDTH = 1440
const ROW_HEIGHT = 42
const HEADER_HEIGHT = 104
const FOOTER_HEIGHT = 28

function durationMs(span: ServiceTraceSpan) {
  return Math.max(0, span.end_time_unix_nano - span.start_time_unix_nano) / 1_000_000
}

function visibleRows(spans: ServiceTraceSpan[], collapsed: Set<string>, filter = '', kindFilter = '', projection?: TraceWaterfallProjection): WaterfallRow[] {
  const normalizedFilter = filter.toLocaleLowerCase()
  const hasFilter = Boolean(normalizedFilter || kindFilter)
  const matchesFilter = (span: ServiceTraceSpan) => {
    const matchesText = !normalizedFilter || `${span.name} ${span.service} ${span.span_id}`.toLocaleLowerCase().includes(normalizedFilter)
    return matchesText && (!kindFilter || span.kind_name === kindFilter)
  }

  if (projection) {
    const byId = new Map(spans.map(span => [span.span_id, span]))
    const projected = projection.rows.flatMap(item => {
      const span = byId.get(item.span_id)
      return span ? [{ ...span, depth: item.depth, hasChildren: item.children.length > 0 }] : []
    })
    const included = new Set<string>()
    const matching = projected.filter(matchesFilter)
    for (const span of matching) {
      included.add(span.span_id)
      let parent = span.parent_span_id
      const seen = new Set<string>()
      while (parent && byId.has(parent) && !seen.has(parent)) {
        included.add(parent)
        seen.add(parent)
        parent = byId.get(parent)?.parent_span_id || null
      }
    }
    const result: WaterfallRow[] = []
    const collapsedDepths: number[] = []
    for (const span of projected) {
      while (collapsedDepths.length && collapsedDepths[collapsedDepths.length - 1]! >= span.depth) collapsedDepths.pop()
      if (hasFilter ? !included.has(span.span_id) : (collapsedDepths.length > 0 && span.depth > collapsedDepths[collapsedDepths.length - 1]!)) continue
      result.push(span)
      if (!hasFilter && collapsed.has(span.span_id)) collapsedDepths.push(span.depth)
    }
    return result
  }
  const byParent = new Map<string | null, ServiceTraceSpan[]>()
  const known = new Set(spans.map(span => span.span_id))
  const byId = new Map(spans.map(span => [span.span_id, span]))
  for (const span of spans) {
    const parent = span.parent_span_id && known.has(span.parent_span_id) ? span.parent_span_id : null
    const children = byParent.get(parent) || []
    children.push(span)
    byParent.set(parent, children)
  }
  for (const children of byParent.values()) children.sort((a, b) => a.start_time_unix_nano - b.start_time_unix_nano || a.span_id.localeCompare(b.span_id))

  const matching = new Set(spans.filter(matchesFilter).map(span => span.span_id))
  const included = new Set(matching)
  if (hasFilter) {
    for (const id of matching) {
      let parent = byId.get(id)?.parent_span_id
      const seen = new Set<string>()
      while (parent && known.has(parent) && !seen.has(parent)) {
        included.add(parent)
        seen.add(parent)
        parent = byId.get(parent)?.parent_span_id || null
      }
    }
  }

  const result: WaterfallRow[] = []
  const visited = new Set<ServiceTraceSpan>()
  const visit = (roots: ServiceTraceSpan[]) => {
    const stack = roots.slice().reverse().map(span => ({ span, depth: 0, visible: true }))
    while (stack.length) {
      const current = stack.pop()!
      if (visited.has(current.span)) continue
      visited.add(current.span)

      if (hasFilter && !included.has(current.span.span_id)) continue

      const children = byParent.get(current.span.span_id) || []
      if (current.visible) result.push({ ...current.span, depth: current.depth, hasChildren: children.length > 0 })
      const showChildren = current.visible && (hasFilter || !collapsed.has(current.span.span_id))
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

function parallelIntervals(spans: ServiceTraceSpan[]): ParallelInterval[] {
  const groups = new Map<string | null, ServiceTraceSpan[]>()
  const known = new Set(spans.map(span => span.span_id))
  for (const span of spans) {
    const parent = span.parent_span_id && known.has(span.parent_span_id) ? span.parent_span_id : null
    const siblings = groups.get(parent) || []
    siblings.push(span)
    groups.set(parent, siblings)
  }
  const intervals: ParallelInterval[] = []
  for (const siblings of groups.values()) {
    if (siblings.length < 2) continue
    const events = new Map<number, number>()
    for (const span of siblings) {
      if (span.end_time_unix_nano <= span.start_time_unix_nano) continue
      events.set(span.start_time_unix_nano, (events.get(span.start_time_unix_nano) || 0) + 1)
      events.set(span.end_time_unix_nano, (events.get(span.end_time_unix_nano) || 0) - 1)
    }
    const points = [...events.keys()].sort((a, b) => a - b)
    let active = 0
    for (let index = 0; index < points.length - 1; index += 1) {
      const start = points[index]!
      active += events.get(start) || 0
      const end = points[index + 1]!
      if (active >= 2 && end > start) intervals.push({ start, end })
    }
  }
  intervals.sort((a, b) => a.start - b.start || a.end - b.end)
  const merged: ParallelInterval[] = []
  for (const interval of intervals) {
    const previous = merged.at(-1)
    if (previous && interval.start <= previous.end) previous.end = Math.max(previous.end, interval.end)
    else merged.push({ ...interval })
  }
  return merged
}

function attributesFor(span: ServiceTraceSpan): Array<[string, unknown]> {
  const value = (span as SpanDetail).attributes
  if (Array.isArray(value)) return value.flatMap(item => {
    if (!item || typeof item !== 'object' || !('key' in item)) return []
    const entry = item as { key: unknown; value?: unknown }
    return typeof entry.key === 'string' ? [[entry.key, entry.value]] : []
  })
  if (value && typeof value === 'object') return Object.entries(value)
  return []
}

function displayValue(value: unknown): string {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value as Record<string, unknown>)
    if (entries.length === 1 && /Value$/.test(entries[0]![0])) return displayValue(entries[0]![1])
  }
  if (typeof value === 'string') return value
  try { return JSON.stringify(value, null, 2) ?? String(value) } catch { return String(value) }
}

function timeLabel(timestamp: number, origin: number) {
  return `+${((timestamp - origin) / 1_000_000).toFixed(2)} ms`
}

function noteTimeLabel(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN')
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

export default function TraceWaterfall({ traceId, spans, waterfall, title, idPrefix = 'trace-waterfall', selectedSpanId, readOnly = false, savingSpan = '', onToggleBookmark, onNoteChange, onSaveAnnotation }: TraceWaterfallProps) {
  const spanIds = useMemo(() => spans.map(span => span.span_id), [spans])
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [noteOpen, setNoteOpen] = useState<Set<string>>(new Set())
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('')
  const [kindFilter, setKindFilter] = useState('')
  const [zoom, setZoom] = useState(1)
  const [focusedSpanId, setFocusedSpanId] = useState<string | null>(selectedSpanId || null)
  const [spanNotes, setSpanNotes] = useState<Record<string, SpanNote[]>>({})
  const [notesLoadingSpan, setNotesLoadingSpan] = useState('')
  const [notesBusy, setNotesBusy] = useState(false)
  const [notesError, setNotesError] = useState('')
  const [noteEditor, setNoteEditor] = useState<string | null>(null)
  const [noteDraft, setNoteDraft] = useState('')
  const kindNames = useMemo(() => [...new Set(spans.map(span => span.kind_name).filter(Boolean))].sort((left, right) => left.localeCompare(right)), [spans])
  const rows = useMemo(() => visibleRows(spans, collapsed, filter.trim(), kindFilter, waterfall), [spans, collapsed, filter, kindFilter, waterfall])
  const filterSummary = [filter.trim() ? `名称“${filter.trim()}”` : '', kindFilter ? `类型 ${kindFilter}` : ''].filter(Boolean).join(' · ')
  const children = useMemo(() => waterfall
    ? new Set(waterfall.rows.filter(row => row.children.length).map(row => row.span_id))
    : new Set(spans.filter(span => span.parent_span_id).map(span => span.parent_span_id as string)), [spans, waterfall])
  const bounds = useMemo(() => {
    if (!spans.length) return { first: 0, last: 0, total: 0 }
    let first = Number.POSITIVE_INFINITY
    let last = Number.NEGATIVE_INFINITY
    for (const span of spans) {
      first = Math.min(first, span.start_time_unix_nano)
      last = Math.max(last, span.end_time_unix_nano)
    }
    return { first, last, total: Math.max(0, last - first) }
  }, [spans])
  const bands = useMemo(() => waterfall
    ? waterfall.parallel_intervals.map(interval => ({ start: interval.start_time_unix_nano, end: interval.end_time_unix_nano, spanIds: interval.span_ids }))
    : parallelIntervals(spans), [spans, waterfall])
  const selected = useMemo(() => spans.find(span => span.span_id === focusedSpanId) || null, [focusedSpanId, spans])
  const selectedDetail = selected as SpanDetail | null

  useEffect(() => {
    if (selectedSpanId) setFocusedSpanId(selectedSpanId)
  }, [selectedSpanId])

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
    if (!selected) return
    let active = true
    const path = `/traces/${encodeURIComponent(traceId)}/spans/${encodeURIComponent(selected.span_id)}/notes`
    setNotesLoadingSpan(selected.span_id)
    setNotesError('')
    api<{ notes: SpanNote[] }>(path).then(result => {
      if (active) setSpanNotes(current => ({ ...current, [selected.span_id]: result.notes }))
    }).catch(reason => {
      if (active) setNotesError(reason instanceof Error ? reason.message : String(reason))
    }).finally(() => {
      if (active) setNotesLoadingSpan(current => current === selected.span_id ? '' : current)
    })
    return () => { active = false }
  }, [selected?.span_id, traceId])

  useEffect(() => {
    setNoteEditor(null)
    setNoteDraft('')
    setNotesError('')
  }, [selected?.span_id])

  useEffect(() => {
    if (!focusedSpanId) return
    const row = document.getElementById(`${idPrefix}-span-${focusedSpanId}`)
    if (row && typeof row.scrollIntoView === 'function') {
      window.requestAnimationFrame?.(() => row.scrollIntoView({ block: 'center', behavior: 'smooth' }))
    }
  }, [idPrefix, focusedSpanId, rows])

  function toggle(spanId: string) {
    setCollapsed(current => {
      const next = new Set(current)
      if (next.has(spanId)) next.delete(spanId)
      else next.add(spanId)
      return next
    })
  }

  function focusSpan(spanId: string) {
    setFocusedSpanId(spanId)
  }

  function locateParent(span: ServiceTraceSpan) {
    if (!span.parent_span_id) return
    setFilter('')
    const byId = new Map(spans.map(item => [item.span_id, item]))
    let current = byId.get(span.parent_span_id)
    const ancestors = new Set<string>()
    while (current?.parent_span_id && byId.has(current.parent_span_id) && !ancestors.has(current.parent_span_id)) {
      ancestors.add(current.parent_span_id)
      current = byId.get(current.parent_span_id)
    }
    setCollapsed(previous => new Set([...previous].filter(id => !ancestors.has(id))))
    setFocusedSpanId(span.parent_span_id)
  }

  function position(value: number) {
    if (!bounds.total) return 0
    return Math.min(100, Math.max(0, ((value - bounds.first) / bounds.total) * 100))
  }

  function width(start: number, end: number) {
    if (!bounds.total) return 0.35
    const left = position(start)
    return Math.min(100 - left, Math.max(0.35, ((end - start) / bounds.total) * 100))
  }

  const request = selectedDetail?.http_request
  const response = selectedDetail?.http_response
  const attributes = selected ? attributesFor(selected) : []
  const selectedNotes = selected ? spanNotes[selected.span_id] ?? selected.span_notes ?? [] : []

  function notesPath(spanId: string, noteId?: string) {
    const collection = `/traces/${encodeURIComponent(traceId)}/spans/${encodeURIComponent(spanId)}/notes`
    return noteId ? `${collection}/${encodeURIComponent(noteId)}` : collection
  }

  async function saveSpanNote() {
    if (!selected || !noteDraft.trim() || notesBusy) return
    setNotesBusy(true)
    setNotesError('')
    try {
      if (noteEditor && noteEditor !== 'new') {
        const saved = await api<SpanNote>(notesPath(selected.span_id, noteEditor), { body: noteDraft.trim() }, 'PATCH')
        setSpanNotes(current => ({ ...current, [selected.span_id]: (current[selected.span_id] ?? selected.span_notes ?? []).map(note => note.id === saved.id ? saved : note) }))
      } else {
        const saved = await api<SpanNote>(notesPath(selected.span_id), { body: noteDraft.trim() }, 'POST')
        setSpanNotes(current => ({ ...current, [selected.span_id]: [...(current[selected.span_id] ?? selected.span_notes ?? []), saved] }))
      }
      setNoteEditor(null)
      setNoteDraft('')
    } catch (reason) {
      setNotesError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setNotesBusy(false)
    }
  }

  async function deleteSpanNote(note: SpanNote) {
    if (!selected || notesBusy) return
    setNotesBusy(true)
    setNotesError('')
    try {
      await api<void>(notesPath(selected.span_id, note.id), undefined, 'DELETE')
      setSpanNotes(current => ({ ...current, [selected.span_id]: (current[selected.span_id] ?? selected.span_notes ?? []).filter(item => item.id !== note.id) }))
      if (noteEditor === note.id) {
        setNoteEditor(null)
        setNoteDraft('')
      }
    } catch (reason) {
      setNotesError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setNotesBusy(false)
    }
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
      <div><strong>{title || '链路瀑布图'}</strong><span>{rows.length}/{spans.length} 个可见 span{filterSummary ? ` · 筛选 ${filterSummary}` : ' · 可收起父调用'}</span></div>
      <button className="button secondary small" onClick={() => void exportPng()} disabled={exporting || !spans.length} aria-label="导出瀑布图 PNG">
        {exporting ? <LoaderCircle size={13} className="spin"/> : <Download size={13}/>} {exporting ? '正在导出…' : '导出瀑布图 PNG'}
      </button>
    </header>
    <div className="trace-waterfall-controls">
      <label className="trace-waterfall-filter"><Search size={13}/><span className="sr-only">按跨度名称筛选</span><input aria-label="按跨度名称筛选" value={filter} onChange={event => setFilter(event.target.value)} placeholder="筛选跨度名称或服务"/></label>
      <label className="trace-waterfall-kind-filter"><span>步骤类型</span><select aria-label="按步骤类型筛选" value={kindFilter} onChange={event => setKindFilter(event.target.value)}><option value="">全部类型</option>{kindNames.map(kind => <option key={kind} value={kind}>{kind}</option>)}</select></label>
      <div className="trace-waterfall-zoom" aria-label="时间轴缩放">
        <button type="button" aria-label="缩小时间轴" title="缩小时间轴" onClick={() => setZoom(value => Math.max(0.5, Math.round((value - 0.25) * 100) / 100))} disabled={zoom <= 0.5}><ZoomOut size={13}/></button>
        <span>{Math.round(zoom * 100)}%</span>
        <button type="button" aria-label="放大时间轴" title="放大时间轴" onClick={() => setZoom(value => Math.min(2, Math.round((value + 0.25) * 100) / 100))} disabled={zoom >= 2}><ZoomIn size={13}/></button>
        <button type="button" className="trace-waterfall-fit" onClick={() => setZoom(1)}>适合宽度</button>
      </div>
    </div>
    <div className="trace-waterfall-chart-scroll">
      <div className="trace-waterfall-chart" style={{ width: `${zoom * 100}%` }}>
        <div className="trace-waterfall-axis-row">
          <div className="trace-waterfall-axis-label">跨度 / 服务</div>
          <div className="trace-waterfall-track trace-waterfall-axis">
            {[0, 0.25, 0.5, 0.75, 1].map(tick => <span key={tick} style={{ left: `${tick * 100}%` }}>{timeLabel(bounds.first + bounds.total * tick, bounds.first)}</span>)}
          </div>
        </div>
        {bands.length > 0 && <div className="trace-waterfall-parallel-row">
          <div className="trace-waterfall-axis-label">并行区间</div>
          <div className="trace-waterfall-track trace-waterfall-parallel-track">
            {bands.map((interval, index) => <span key={`${interval.start}-${interval.end}-${index}`} className="trace-waterfall-parallel-band" style={{ left: `${position(interval.start)}%`, width: `${width(interval.start, interval.end)}%` }} title={`并行执行 · ${timeLabel(interval.start, bounds.first)} - ${timeLabel(interval.end, bounds.first)}${interval.spanIds?.length ? ` · ${interval.spanIds.length} 个跨度` : ''}`} />)}
          </div>
        </div>}
        {rows.length ? rows.map(span => <div id={`${idPrefix}-span-${span.span_id}`} className={`trace-waterfall-chart-row${focusedSpanId === span.span_id ? ' selected' : ''}`} key={span.span_id}>
          <div className="trace-waterfall-row-label" style={{ paddingLeft: `${span.depth * 14 + 5}px` }}>
            {span.hasChildren && children.has(span.span_id) ? <button type="button" className="trace-waterfall-toggle" aria-label={`${collapsed.has(span.span_id) ? '展开' : '收起'} ${span.name || span.span_id}`} aria-expanded={!collapsed.has(span.span_id)} onClick={() => toggle(span.span_id)}>{collapsed.has(span.span_id) ? <ChevronRight size={13}/> : <ChevronDown size={13}/>}</button> : <span className="trace-waterfall-toggle-placeholder"/>}
            <button type="button" className="trace-waterfall-span-select" onClick={() => focusSpan(span.span_id)} aria-label={`查看 ${span.name || span.span_id} 详情`}>
              <strong>{span.name || span.span_id}</strong><span>{span.service} · {durationMs(span).toFixed(2)} ms</span>
            </button>
            <span className={`trace-waterfall-status ${span.error ? 'error' : ''}`}>{span.error ? 'ERROR' : 'OK'}</span>
            {!readOnly && <div className="trace-waterfall-row-actions">
              <button type="button" className={`trace-waterfall-bookmark${span.bookmarked ? ' bookmarked' : ''}`} aria-label={`${span.bookmarked ? '取消' : '添加'} ${span.name || span.span_id}收藏`} aria-pressed={!!span.bookmarked} onClick={() => onToggleBookmark?.(span)}><Bookmark size={11}/></button>
              {(spanNotes[span.span_id] ?? span.span_notes ?? []).length > 0 && <button type="button" className="trace-waterfall-note-count" aria-label={`查看 ${span.name || span.span_id} 的排查注释`} onClick={() => focusSpan(span.span_id)}>{(spanNotes[span.span_id] ?? span.span_notes ?? []).length} 条</button>}
              <button type="button" className="trace-waterfall-note-toggle" aria-label={`${noteOpen.has(span.span_id) ? '关闭' : span.note ? '编辑' : '添加'} ${span.name || span.span_id}备注`} aria-expanded={noteOpen.has(span.span_id)} onClick={() => setNoteOpen(current => {
                const next = new Set(current)
                if (next.has(span.span_id)) next.delete(span.span_id)
                else next.add(span.span_id)
                return next
              })}>{span.note ? '备注' : '+'}</button>
            </div>}
          </div>
          <div className="trace-waterfall-track trace-waterfall-span-track">
            <button type="button" className={`trace-waterfall-span-bar${span.error ? ' error' : ''}`} style={{ left: `${position(span.start_time_unix_nano)}%`, width: `${width(span.start_time_unix_nano, span.end_time_unix_nano)}%` }} title={`${span.name || span.span_id} · ${timeLabel(span.start_time_unix_nano, bounds.first)} - ${timeLabel(span.end_time_unix_nano, bounds.first)} · ${durationMs(span).toFixed(2)} ms`} aria-label={`查看 ${span.name || span.span_id} · 开始 ${timeLabel(span.start_time_unix_nano, bounds.first)} · 耗时 ${durationMs(span).toFixed(2)} 毫秒`} onClick={() => focusSpan(span.span_id)}/>
          </div>
          {!readOnly && noteOpen.has(span.span_id) && <div className="trace-waterfall-note-editor">
            <label htmlFor={`trace-waterfall-note-${span.span_id}`}>排查备注</label>
            <textarea id={`trace-waterfall-note-${span.span_id}`} aria-label={`${span.name || span.span_id}备注内容`} rows={2} maxLength={500} value={span.note || ''} onChange={event => onNoteChange?.(span.span_id, event.target.value)} placeholder="记录需要继续排查的线索…"/>
            <button type="button" className="trace-waterfall-save-note" disabled={!onSaveAnnotation || savingSpan === `${span.trace_id}/${span.span_id}`} onClick={() => onSaveAnnotation?.(span)}>{savingSpan === `${span.trace_id}/${span.span_id}` ? '正在保存…' : '保存备注'}</button>
          </div>}
        </div>) : <p className="trace-waterfall-empty">{filter.trim() || kindFilter ? '没有匹配的跨度。' : '当前链路没有可展示的 span。'}</p>}
      </div>
    </div>
    {selected && <aside className="trace-waterfall-detail" aria-label="跨度详情">
      <div className="trace-waterfall-detail-heading"><div><strong>{selected.name || selected.span_id}</strong><span>{selected.service} · {durationMs(selected).toFixed(2)} ms</span></div>{selected.parent_span_id && <button type="button" className="trace-waterfall-parent-link" onClick={() => locateParent(selected)}><ArrowUp size={12}/>定位父跨度</button>}</div>
      <dl className="trace-waterfall-detail-times"><div><dt>开始</dt><dd>{timeLabel(selected.start_time_unix_nano, bounds.first)}</dd></div><div><dt>结束</dt><dd>{timeLabel(selected.end_time_unix_nano, bounds.first)}</dd></div><div><dt>耗时</dt><dd>{durationMs(selected).toFixed(2)} ms</dd></div><div><dt>父跨度</dt><dd>{selected.parent_span_id || '根跨度'}</dd></div></dl>
      <div className="trace-waterfall-detail-id">Span ID：{selected.span_id}</div>
      {selected.note && <p className="trace-waterfall-detail-note">备注：{selected.note}</p>}
      <section className="trace-waterfall-detail-notes" aria-label="步骤排查注释">
        <div className="trace-waterfall-detail-notes-heading"><h4>排查注释（{selectedNotes.length}）</h4>{!readOnly && <button type="button" onClick={() => { setNoteEditor('new'); setNoteDraft(''); setNotesError('') }}>添加注释</button>}</div>
        {notesLoadingSpan === selected.span_id && <p className="trace-waterfall-notes-status" role="status">正在读取排查注释…</p>}
        {notesError && <p className="trace-waterfall-error" role="alert">{notesError}</p>}
        {selectedNotes.length ? <div className="trace-waterfall-note-list">{selectedNotes.map((note, index) => <article key={note.id}>
          <p>{note.body}</p>
          <div className="trace-waterfall-note-meta"><time dateTime={note.created_at}>创建于 {noteTimeLabel(note.created_at)}</time>{note.updated_at !== note.created_at && <time dateTime={note.updated_at}>更新于 {noteTimeLabel(note.updated_at)}</time>}</div>
          {!readOnly && <div className="trace-waterfall-note-actions">
            <button type="button" onClick={() => { setNoteEditor(note.id); setNoteDraft(note.body); setNotesError('') }} aria-label={`编辑第 ${index + 1} 条排查注释`}>编辑</button>
            <button type="button" disabled={notesBusy} onClick={() => void deleteSpanNote(note)} aria-label={`删除第 ${index + 1} 条排查注释`}>删除</button>
          </div>}
        </article>)}</div> : <p className="trace-waterfall-notes-status">此步骤还没有排查注释。</p>}
        {!readOnly && noteEditor && <div className="trace-waterfall-note-form">
          <label htmlFor="trace-waterfall-span-note">{noteEditor === 'new' ? '新增排查注释' : '编辑排查注释'}</label>
          <textarea id="trace-waterfall-span-note" aria-label="排查注释内容" rows={3} maxLength={4000} value={noteDraft} onChange={event => setNoteDraft(event.target.value)} placeholder="记录观察和后续处理事项…"/>
          <div><button type="button" disabled={!noteDraft.trim() || notesBusy} onClick={() => void saveSpanNote()}>{notesBusy ? '正在保存…' : '保存注释'}</button><button type="button" disabled={notesBusy} onClick={() => { setNoteEditor(null); setNoteDraft('') }}>取消</button></div>
        </div>}
      </section>
      {(request || response) && <div className="trace-waterfall-io">
        {request && <div><h4>输入 / 请求</h4><pre>{displayValue(request)}</pre></div>}
        {response && <div><h4>输出 / 响应</h4><pre>{displayValue(response)}</pre></div>}
      </div>}
      {attributes.length > 0 && <div className="trace-waterfall-attributes"><h4>跨度属性</h4><dl>{attributes.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{displayValue(value)}</dd></div>)}</dl></div>}
      {selectedDetail?.events?.length ? <div className="trace-waterfall-events"><h4>事件</h4>{selectedDetail.events.map((event, index) => <div key={`${event.name || 'event'}-${index}`}><strong>{event.name || `事件 ${index + 1}`}</strong>{event.time_unix_nano && <span>{timeLabel(event.time_unix_nano, bounds.first)}</span>}{event.attributes !== undefined && event.attributes !== null && <pre>{displayValue(event.attributes)}</pre>}</div>)}</div> : null}
      {!request && !response && attributes.length === 0 && !selectedDetail?.events?.length && <p className="trace-waterfall-empty">此跨度没有输入输出或属性记录。</p>}
    </aside>}
    {error && <p className="trace-waterfall-error" role="alert">{error}</p>}
  </section>
}

