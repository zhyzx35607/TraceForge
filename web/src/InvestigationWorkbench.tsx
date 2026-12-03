import { useState } from 'react'
import ServiceMap from './ServiceMap'
import InvestigationWorkspaces from './InvestigationWorkspaces'
import type { InvestigationSpanRef } from './types'

export default function InvestigationWorkbench({ refreshKey = 0 }: { refreshKey?: number }) {
  const [selectedSpanIds, setSelectedSpanIds] = useState<InvestigationSpanRef[]>([])
  function toggleSpan(span: InvestigationSpanRef) {
    setSelectedSpanIds(current => current.some(item => item.trace_id === span.trace_id && item.span_id === span.span_id)
      ? current.filter(item => item.trace_id !== span.trace_id || item.span_id !== span.span_id)
      : [...current, span])
  }
  return <div className="investigation-workbench">
    <ServiceMap refreshKey={refreshKey} selectedSpanIds={selectedSpanIds} onToggleSpan={toggleSpan}/>
    <InvestigationWorkspaces selectedSpanIds={selectedSpanIds} onClearSelection={() => setSelectedSpanIds([])}/>
  </div>
}
