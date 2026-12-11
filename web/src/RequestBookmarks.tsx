import { useCallback, useEffect, useState } from 'react'
import { AlertCircle, ArrowRight, Bookmark, Clock3, RefreshCw } from 'lucide-react'
import { api } from './api'
import type { RequestBookmark } from './types'
import './request-bookmarks.css'

type BookmarkResponse = { bookmarks: RequestBookmark[]; total: number }

function displayTime(value: string | null | undefined) {
  if (!value) return '时间未知'
  const parsed = new Date(value)
  return Number.isFinite(parsed.getTime()) ? parsed.toLocaleString('zh-CN') : '时间未知'
}

function statusLabel(bookmark: RequestBookmark) {
  if (bookmark.http_status_code !== null && bookmark.http_status_code !== undefined) return `HTTP ${bookmark.http_status_code}`
  const status = (bookmark.status || '').toLowerCase()
  if (['error', 'failed', 'failure'].includes(status)) return '失败'
  if (['ok', 'success'].includes(status)) return '成功'
  return '状态未知'
}

function isFailure(bookmark: RequestBookmark) {
  return (bookmark.http_status_code !== null && bookmark.http_status_code >= 400)
    || ['error', 'failed', 'failure'].includes((bookmark.status || '').toLowerCase())
}

export default function RequestBookmarks({ onOpenTrace }: { onOpenTrace: (traceId: string) => void }) {
  const [bookmarks, setBookmarks] = useState<RequestBookmark[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async (manual = false) => {
    if (manual) setRefreshing(true)
    else setLoading(true)
    setError('')
    try {
      const result = await api<BookmarkResponse>('/request-bookmarks')
      setBookmarks(result.bookmarks || [])
      setTotal(result.total ?? result.bookmarks?.length ?? 0)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  return <section className="content-panel request-bookmarks-panel">
    <header className="panel-title">
      <div className="panel-title-copy"><Bookmark size={19}/><div><h3>已收藏的请求链路</h3><p>共 {total.toLocaleString('zh-CN')} 条 · 收藏会保存在本地工作区</p></div></div>
      <button className="button secondary small" onClick={() => void load(true)} disabled={loading || refreshing}><RefreshCw size={13} className={refreshing ? 'spin' : ''}/>{refreshing ? '刷新中…' : '刷新'}</button>
    </header>
    {error && <div className="request-bookmarks-error"><AlertCircle size={16}/><span>{error}</span><button className="link-button" onClick={() => void load(true)}>重试</button></div>}
    {loading ? <div className="loading-state"><RefreshCw size={20} className="spin"/>正在读取请求收藏…</div>
      : bookmarks.length ? <div className="request-bookmark-list">{bookmarks.map(bookmark => <article className="request-bookmark-card" key={bookmark.trace_id}>
        <div className="request-bookmark-main">
          <div className="request-bookmark-heading"><span className={`request-bookmark-status ${isFailure(bookmark) ? 'failed' : ''}`}>{statusLabel(bookmark)}</span><span className="request-bookmark-service">{bookmark.entry_service || '未知服务'}</span><time><Clock3 size={12}/>{displayTime(bookmark.started_at)}</time></div>
          <h4 title={bookmark.path || undefined}>{bookmark.path || '未记录请求路径'}</h4>
          <p className="request-bookmark-note">{bookmark.note?.trim() || '未填写备注'}</p>
          <div className="request-bookmark-meta"><code>{bookmark.trace_id}</code>{bookmark.duration_ms !== null && bookmark.duration_ms !== undefined && <span>耗时 {bookmark.duration_ms.toLocaleString('zh-CN')} 毫秒</span>}</div>
        </div>
        <button className="button secondary request-bookmark-open" onClick={() => onOpenTrace(bookmark.trace_id)}>打开请求详情<ArrowRight size={14}/></button>
      </article>)}</div>
      : !error && <div className="request-bookmarks-empty"><span><Bookmark size={22}/></span><h3>还没有收藏请求</h3><p>在请求搜索结果或请求详情中收藏需要持续关注的链路，它们会集中显示在这里。</p></div>}
  </section>
}
