import { useEffect, useState } from 'react'
import { ArrowDownToLine, ArrowUpRight, BookmarkPlus, Clipboard, FileText, LoaderCircle, Plus, Save, Share2 } from 'lucide-react'
import { api, downloadInvestigationExport } from './api'
import type { Investigation, InvestigationSpanRef } from './types'
import './investigation-workspaces.css'

function spanKey(span: InvestigationSpanRef) { return `${span.trace_id}/${span.span_id}` }
function isSafeSourceUrl(value?: string | null) { return !!value && ((value.startsWith('/') && !value.startsWith('//')) || /^https?:\/\//i.test(value)) }

export default function InvestigationWorkspaces({ selectedSpanIds, onClearSelection }: {
  selectedSpanIds: InvestigationSpanRef[]
  onClearSelection: () => void
}) {
  const [investigations, setInvestigations] = useState<Investigation[]>([])
  const [current, setCurrent] = useState<Investigation | null>(null)
  const [editSpanIds, setEditSpanIds] = useState<InvestigationSpanRef[]>([])
  const [createTitle, setCreateTitle] = useState('')
  const [createOwner, setCreateOwner] = useState('')
  const [title, setTitle] = useState('')
  const [owner, setOwner] = useState('')
  const [filterLabel, setFilterLabel] = useState('')
  const [filterSeverity, setFilterSeverity] = useState('all')
  const [errorsOnly, setErrorsOnly] = useState(false)
  const [shareUrl, setShareUrl] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')

  async function refreshList(openId?: string) {
    const items = await api<Investigation[]>('/investigations')
    setInvestigations(items)
    if (openId) await open(openId, false)
  }

  useEffect(() => {
    let disposed = false
    const requestedId = new URLSearchParams(window.location.search).get('investigation') || undefined
    api<Investigation[]>('/investigations').then(async items => {
      if (disposed) return
      setInvestigations(items)
      if (requestedId) {
        try {
          const detail = await api<Investigation>(`/investigations/${encodeURIComponent(requestedId)}`)
          if (!disposed) setCurrentDetail(detail)
        } catch (reason) { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) }
      }
    }).catch(reason => { if (!disposed) setError(reason instanceof Error ? reason.message : String(reason)) })
    return () => { disposed = true }
  }, [])

  function setCurrentDetail(detail: Investigation) {
    setCurrent(detail)
    setTitle(detail.title)
    setOwner(detail.owner)
    setEditSpanIds(detail.span_ids || detail.spans.map(span => ({ trace_id: span.trace_id, span_id: span.span_id })))
    setShareUrl('')
  }

  async function open(id: string, updateLocation = true) {
    setBusy(`open:${id}`)
    setError('')
    setFilterLabel('')
    setFilterSeverity('all')
    setErrorsOnly(false)
    try {
      const detail = await api<Investigation>(`/investigations/${encodeURIComponent(id)}`)
      setCurrentDetail(detail)
      if (updateLocation) {
        const url = new URL(window.location.href)
        url.searchParams.set('view', 'service_map')
        url.searchParams.set('investigation', id)
        window.history.replaceState(null, '', url)
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy('') }
  }

  function toggleSpan(span: InvestigationSpanRef) {
    setEditSpanIds(currentIds => currentIds.some(item => spanKey(item) === spanKey(span))
      ? currentIds.filter(item => spanKey(item) !== spanKey(span))
      : [...currentIds, span])
  }

  async function create() {
    if (!createTitle.trim() || !selectedSpanIds.length) return
    setBusy('create')
    setError('')
    try {
      const detail = await api<Investigation>('/investigations', { title: createTitle.trim(), owner: createOwner.trim(), span_ids: selectedSpanIds })
      setCurrentDetail(detail)
      setCreateTitle('')
      setCreateOwner('')
      setFilterLabel('')
      setFilterSeverity('all')
      setErrorsOnly(false)
      await refreshList()
      onClearSelection()
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy('') }
  }

  async function save() {
    if (!current || !title.trim()) return
    setBusy('save')
    setError('')
    try {
      const detail = await api<Investigation>(`/investigations/${encodeURIComponent(current.id)}`, {
        title: title.trim(), owner: owner.trim(), span_ids: editSpanIds,
      }, 'PUT')
      setCurrentDetail(detail)
      await refreshList()
      setMessage('调查工作区已保存。')
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy('') }
  }

  async function applyFilters() {
    if (!current) return
    const query = new URLSearchParams()
    if (filterLabel.trim()) query.set('label', filterLabel.trim())
    if (filterSeverity !== 'all') query.set('severity', filterSeverity)
    if (errorsOnly) query.set('errors_only', 'true')
    const queryString = query.toString()
    setBusy('filter')
    setError('')
    try {
      const detail = await api<Investigation>(`/investigations/${encodeURIComponent(current.id)}${queryString ? `?${queryString}` : ''}`)
      setCurrent(detail)
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy('') }
  }

  async function share() {
    if (!current) return
    const url = new URL(window.location.href)
    url.searchParams.set('view', 'service_map')
    url.searchParams.set('investigation', current.id)
    setShareUrl(url.toString())
    try {
      await navigator.clipboard.writeText(url.toString())
      setMessage('可分享链接已复制。')
    } catch { setMessage('复制链接失败，可手动复制下方地址。') }
  }

  async function exportReport(format: 'html' | 'markdown') {
    if (!current) return
    setBusy(`export:${format}`)
    setError('')
    try {
      await downloadInvestigationExport(current.id, format)
      setMessage(`${format === 'html' ? 'HTML' : 'Markdown'} 报告已下载。`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy('') }
  }

  const currentSpanCount = current?.span_ids?.length ?? current?.spans?.length ?? 0
  const visibleSpans = (current?.spans || []).filter(span => editSpanIds.some(item => spanKey(item) === spanKey(span)))

  return <section className="investigation-workspaces" aria-label="调查工作区">
    <div className="investigation-workspaces-heading"><div><span className="eyebrow">SAVED INVESTIGATIONS</span><h2>调查工作区 <span>{investigations.length}</span></h2><p>保存选中的 spans，之后可重新打开、分享或导出。</p></div><button className="icon-button" aria-label="刷新调查工作区" title="刷新" onClick={() => void refreshList().catch(reason => setError(String(reason)))}><Share2 size={15}/></button></div>
    {(error || message) && <div className={error ? 'investigation-notice error' : 'investigation-notice'} role={error ? 'alert' : 'status'}>{error || message}</div>}
    <div className="investigation-workspaces-grid">
      <section className="investigation-create">
        <div className="investigation-panel-title"><BookmarkPlus size={16}/><div><h3>{current ? '新建调查' : '从选中 spans 创建'}</h3><p>{selectedSpanIds.length} 个 span 已选择</p></div></div>
        <label>标题<input aria-label="新调查标题" value={createTitle} onChange={event => setCreateTitle(event.target.value)} placeholder="例如：checkout 延迟排查"/></label>
        <label>负责人<input aria-label="新调查负责人" value={createOwner} onChange={event => setCreateOwner(event.target.value)} placeholder="姓名或团队"/></label>
        <button className="button primary" disabled={busy !== '' || !selectedSpanIds.length || !createTitle.trim()} onClick={() => void create()}>{busy === 'create' ? <LoaderCircle size={14} className="spin"/> : <Plus size={14}/>}创建调查 ({selectedSpanIds.length})</button>
        {!selectedSpanIds.length && <small className="investigation-hint">在上方 trace detail 中选择可疑 span。</small>}
        <div className="investigation-list-heading">已保存 <span>{investigations.length}</span></div>
        <div className="investigation-list">{investigations.length ? investigations.map(item => <button key={item.id} className={`investigation-list-item ${current?.id === item.id ? 'selected' : ''}`} onClick={() => void open(item.id)} disabled={busy.startsWith('open:')}>
          <strong>{item.title}</strong><span>{item.owner || '未设置负责人'} · {item.span_ids?.length ?? item.spans?.length ?? 0} spans</span><small>{new Date(item.updated_at).toLocaleString()}</small>
        </button>) : <p className="investigation-empty">尚无保存的调查。</p>}</div>
      </section>
      <section className="investigation-detail">
        {!current ? <div className="investigation-empty-detail"><FileText size={21}/><strong>选择或创建调查</strong><span>保存后会在这里显示过滤后的 spans 和源 trace 链接。</span></div> : <>
          <div className="investigation-detail-title"><div><span className="eyebrow">INVESTIGATION / {current.id.slice(0, 12)}</span><h3>{current.title}</h3><span>{current.owner || '未设置负责人'} · {visibleSpans.length} spans</span></div><div className="investigation-actions">
            <button className="button secondary small" onClick={() => void share()}><Clipboard size={13}/>分享</button>
            <button className="button secondary small" disabled={busy !== ''} onClick={() => void exportReport('html')}>{busy === 'export:html' ? <LoaderCircle size={12} className="spin"/> : <ArrowDownToLine size={12}/>}HTML</button>
            <button className="button secondary small" disabled={busy !== ''} onClick={() => void exportReport('markdown')}>{busy === 'export:markdown' ? <LoaderCircle size={12} className="spin"/> : <ArrowDownToLine size={12}/>}Markdown</button>
          </div></div>
          {shareUrl && <div className="investigation-share-link"><span>分享链接</span><input aria-label="分享链接" readOnly value={shareUrl}/><a href={shareUrl}><ArrowUpRight size={13}/>打开</a></div>}
          <div className="investigation-edit-meta"><label>标题<input aria-label="工作区标题" value={title} onChange={event => setTitle(event.target.value)}/></label><label>负责人<input aria-label="工作区负责人" value={owner} onChange={event => setOwner(event.target.value)}/></label></div>
          <div className="investigation-span-heading"><div><strong>聚焦 spans</strong><span>取消勾选可从工作区移除；也可加入上方当前选择。</span></div><button className="button secondary small" disabled={!selectedSpanIds.length} onClick={() => setEditSpanIds(items => [...items, ...selectedSpanIds.filter(span => !items.some(item => spanKey(item) === spanKey(span)))])}><Plus size={12}/>加入当前选择</button></div>
          <div className="investigation-filters">
            <label>标签<input aria-label="按标签筛选" value={filterLabel} onChange={event => setFilterLabel(event.target.value)} placeholder="标签"/></label>
            <label>严重性<select aria-label="按严重性筛选" value={filterSeverity} onChange={event => setFilterSeverity(event.target.value)}><option value="all">全部</option><option value="low">低</option><option value="medium">中</option><option value="high">高</option><option value="critical">严重</option></select></label>
            <label className="investigation-errors-filter"><input type="checkbox" checked={errorsOnly} onChange={event => setErrorsOnly(event.target.checked)}/>仅错误</label>
            <button className="button secondary small" disabled={busy !== ''} onClick={() => void applyFilters()}>{busy === 'filter' ? <LoaderCircle size={12} className="spin"/> : null}筛选</button>
          </div>
          {visibleSpans.length ? <div className="investigation-span-list">{visibleSpans.map(span => <article key={spanKey(span)}>
            <label className="investigation-span-select"><input type="checkbox" checked={editSpanIds.some(item => spanKey(item) === spanKey(span))} onChange={() => toggleSpan({ trace_id: span.trace_id, span_id: span.span_id })}/><span><strong>{span.service} · {span.name || span.span_id}</strong><small>{span.kind_name} · {span.severity || 'medium'} · {span.error ? 'ERROR' : 'OK'} · {((span.end_time_unix_nano - span.start_time_unix_nano) / 1_000_000).toFixed(2)} ms</small></span></label>
            {span.bookmarked && <span className="investigation-bookmark">书签</span>}{span.labels?.map(label => <span className="investigation-label" key={label}>{label}</span>)}
            {span.error_message && <p className="investigation-span-error">{span.error_message}</p>}
            {span.note && <p>{span.note}</p>}<time>{new Date(span.start_time_unix_nano / 1_000_000).toLocaleString()}</time>
            {isSafeSourceUrl(span.source_url) && <a className="investigation-source" href={span.source_url!} target="_blank" rel="noreferrer">打开源 trace <ArrowUpRight size={12}/></a>}
          </article>)}</div> : <p className="investigation-empty">当前没有已加入的 span。可从当前 trace 选择后加入。</p>}
          <div className="investigation-detail-footer"><span>{currentSpanCount} 个原始 spans · 工作区修改需保存</span><button className="button primary small" disabled={busy !== '' || !title.trim()} onClick={() => void save()}>{busy === 'save' ? <LoaderCircle size={12} className="spin"/> : <Save size={13}/>}保存修改</button></div>
        </>}
      </section>
    </div>
  </section>
}
