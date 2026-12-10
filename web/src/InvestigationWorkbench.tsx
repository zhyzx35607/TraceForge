import { useCallback, useState } from 'react'
import ServiceMap from './ServiceMap'
import InvestigationWorkspaces from './InvestigationWorkspaces'
import SpanBookmarkChecklist from './SpanBookmarkChecklist'
import type { InvestigationSpanRef, SpanBookmark } from './types'

export default function InvestigationWorkbench({ refreshKey = 0 }: { refreshKey?: number }) {
  const [selectedSpanIds, setSelectedSpanIds] = useState<InvestigationSpanRef[]>([])
  const [bookmarkRefreshKey, setBookmarkRefreshKey] = useState(0)
  const [openTarget, setOpenTarget] = useState<(InvestigationSpanRef & { requestId: number }) | null>(null)
  const notifyBookmarkChange = useCallback(() => setBookmarkRefreshKey(current => current + 1), [])
  function toggleSpan(span: InvestigationSpanRef) {
    setSelectedSpanIds(current => current.some(item => item.trace_id === span.trace_id && item.span_id === span.span_id)
      ? current.filter(item => item.trace_id !== span.trace_id || item.span_id !== span.span_id)
      : [...current, span])
  }
  function openBookmark(bookmark: SpanBookmark) {
    setOpenTarget(current => ({ trace_id: bookmark.trace_id, span_id: bookmark.span_id, requestId: (current?.requestId || 0) + 1 }))
  }
  return <div className="investigation-workbench">
    <SpanBookmarkChecklist refreshKey={refreshKey + bookmarkRefreshKey} onOpen={openBookmark}/>
    <ServiceMap refreshKey={refreshKey} selectedSpanIds={selectedSpanIds} onToggleSpan={toggleSpan} openTarget={openTarget} onBookmarkChange={notifyBookmarkChange}/>
    <InvestigationWorkspaces selectedSpanIds={selectedSpanIds} onClearSelection={() => setSelectedSpanIds([])}/>
  </div>
}
