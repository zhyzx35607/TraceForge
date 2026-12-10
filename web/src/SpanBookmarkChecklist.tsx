import { useEffect, useState } from 'react'
import { ArrowUpRight, Bookmark, LoaderCircle, Trash2 } from 'lucide-react'
import { api } from './api'
import type { SpanBookmark, SpanBookmarkList } from './types'
import './span-bookmark-checklist.css'

function bookmarkKey(bookmark: SpanBookmark) {
  return `${bookmark.trace_id}/${bookmark.span_id}`
}

export default function SpanBookmarkChecklist({ refreshKey = 0, onOpen }: {
  refreshKey?: number
  onOpen: (bookmark: SpanBookmark) => void
}) {
  const [service, setService] = useState('')
  const [list, setList] = useState<SpanBookmarkList>({ bookmarks: [], services: [] })
  const [loading, setLoading] = useState(true)
  const [removing, setRemoving] = useState('')
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)

  useEffect(() => {
    let disposed = false
    setLoading(true)
    const query = service ? `?service=${encodeURIComponent(service)}` : ''
    api<SpanBookmarkList>(`/span-bookmarks${query}`).then(result => {
      if (!disposed) {
        setList(result)
        setError('')
      }
    }).catch(reason => {
      if (!disposed) setError(reason instanceof Error ? reason.message : String(reason))
    }).finally(() => { if (!disposed) setLoading(false) })
    return () => { disposed = true }
  }, [service, refreshKey, reload])

  async function removeBookmark(bookmark: SpanBookmark) {
    const key = bookmarkKey(bookmark)
    setRemoving(key)
    setError('')
    try {
      await api(`/traces/${encodeURIComponent(bookmark.trace_id)}/spans/${encodeURIComponent(bookmark.span_id)}/annotation`, {
        bookmarked: false,
        labels: bookmark.labels,
        note: bookmark.note,
        severity: bookmark.severity,
      }, 'PUT')
      setReload(current => current + 1)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setRemoving('')
    }
  }

  return <section className="span-bookmark-checklist" aria-labelledby="span-bookmark-title">
    <div className="span-bookmark-heading">
      <div><span className="eyebrow">TRIAGE / BOOKMARKS</span><h2 id="span-bookmark-title"><Bookmark size={15}/>收藏的异常 spans <span>{list.bookmarks.length}</span></h2>
        <p>集中查看已标记的调用片段，跳回原 trace 继续排查。</p>
      </div>
      <label>按服务筛选
        <select aria-label="按服务筛选" value={service} onChange={event => setService(event.target.value)}>
          <option value="">全部服务</option>
          {list.services.map(name => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
    </div>
    {error && <p className="span-bookmark-error" role="alert">{error}</p>}
    {loading ? <p className="span-bookmark-empty" role="status"><LoaderCircle size={13} className="spin"/>正在加载收藏…</p>
      : list.bookmarks.length ? <div className="span-bookmark-list">{list.bookmarks.map(bookmark => <article className="span-bookmark-row" key={bookmarkKey(bookmark)}>
        <div className="span-bookmark-main">
          <div className="span-bookmark-title"><strong>{bookmark.name || 'Span'}</strong><span className={`span-bookmark-severity severity-${bookmark.severity}`}>{bookmark.severity}</span></div>
          <div className="span-bookmark-meta"><span>{bookmark.service}</span><span>{bookmark.duration_ms.toFixed(2)} ms</span><time>{new Date(bookmark.trace_time).toLocaleString('zh-CN')}</time></div>
          {bookmark.labels.length > 0 && <div className="span-bookmark-labels">{bookmark.labels.map(label => <span key={label}>{label}</span>)}</div>}
          {bookmark.note && <p>{bookmark.note}</p>}
          <code>trace {bookmark.trace_id} · span {bookmark.span_id}</code>
        </div>
        <div className="span-bookmark-actions">
          <button type="button" className="button secondary small" onClick={() => onOpen(bookmark)}><ArrowUpRight size={12}/>跳转到 span</button>
          <button type="button" className="link-button" aria-label={`取消收藏 ${bookmark.service} ${bookmark.name || bookmark.span_id}`} disabled={removing === bookmarkKey(bookmark)} onClick={() => void removeBookmark(bookmark)}>
            {removing === bookmarkKey(bookmark) ? <LoaderCircle size={12} className="spin"/> : <Trash2 size={12}/>}取消收藏
          </button>
        </div>
      </article>)}</div>
      : <p className="span-bookmark-empty">{service ? '该服务暂无收藏的 span。' : '还没有收藏的 span。可在链路详情中为异常调用添加书签。'}</p>}
  </section>
}
