export const TOKEN_KEY = 'traceforge-api-token'
const USER_KEY = 'traceforge-user-id'

function userId() {
  let id = localStorage.getItem(USER_KEY)
  if (!id || !/^[a-f0-9]{32}$/.test(id)) {
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    id = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('')
    localStorage.setItem(USER_KEY, id)
  }
  return id
}

export async function api<T>(path: string, body?: unknown, method?: 'POST' | 'PUT' | 'PATCH' | 'DELETE'): Promise<T> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 15000)
  const token = sessionStorage.getItem(TOKEN_KEY)
  try {
    const response = await fetch(`/api${path}`, {
      method: method || (body === undefined ? 'GET' : 'POST'),
      headers: { 'X-TraceForge-User': userId(), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal,
    })
    const data = await response.json().catch(() => null)
    if (!response.ok) {
      const detail = data?.detail
      const message = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : `请求失败（HTTP ${response.status}）`
      const failure = new Error(response.status === 401 ? `访问凭证无效或缺失。请在连接设置中填写 API Token。${message}` : message) as Error & { status?: number }
      failure.status = response.status
      throw failure
    }
    return data as T
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw new Error('请求超时，请检查后端服务是否正在运行。')
    if (error instanceof TypeError) throw new Error('无法连接后端服务。请确认 TraceForge 服务已在 127.0.0.1:8710 启动。')
    throw error
  } finally { window.clearTimeout(timeout) }
}

export async function apiBlob(path: string, body: unknown): Promise<Blob> {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const response = await fetch(`/api${path}`, {
    method: 'POST',
    headers: { 'X-TraceForge-User': userId(), 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const detail = typeof data?.detail === 'string' ? data.detail : `请求失败（HTTP ${response.status}）`
    throw new Error(response.status === 401 ? `访问凭证无效或缺失。请在连接设置中填写 API Token。${detail}` : detail)
  }
  return response.blob()
}

export async function importTraceFile<T>(file: File): Promise<T> {
  if (file.size > 16_000_000) throw new Error('OTLP JSON 超过 16 MB 限制。')
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 15000)
  const token = sessionStorage.getItem(TOKEN_KEY)
  try {
    const response = await fetch('/api/traces/import', {
      method: 'POST', headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: file, signal: controller.signal,
    })
    const data = await response.json().catch(() => null)
    if (!response.ok) {
      const detail = data?.detail
      const message = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : `请求失败（HTTP ${response.status}）`
      throw new Error(response.status === 401 ? `访问凭证无效或缺失。请在连接设置中填写 API Token。${message}` : message)
    }
    return data as T
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw new Error('导入超时，请检查后端服务是否正在运行。')
    if (error instanceof TypeError) throw new Error('无法连接后端服务。请确认 TraceForge 服务已在 127.0.0.1:8710 启动。')
    throw error
  } finally { window.clearTimeout(timeout) }
}

export async function downloadArtifact(id: string) {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const response = await fetch(`/api/runs/${encodeURIComponent(id)}/artifact`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(typeof data.detail === 'string' ? data.detail : '下载补丁失败')
  }
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url; link.download = `traceforge-${id}.patch`; link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export type ReportFormat = 'markdown' | 'json'

export async function downloadTraceFlamegraph(traceId: string) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 15000)
  const token = sessionStorage.getItem(TOKEN_KEY)
  try {
    const response = await fetch(`/api/traces/${encodeURIComponent(traceId)}/flamegraph.svg`, {
      headers: { 'X-TraceForge-User': userId(), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      signal: controller.signal,
      cache: 'no-store',
    })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      const detail = typeof data?.detail === 'string' ? data.detail : `SVG 导出失败（HTTP ${response.status}）`
      throw new Error(response.status === 401 ? `访问凭证无效或缺失。请在连接设置中填写 API Token。${detail}` : detail)
    }
    if (response.headers.get('Content-Type')?.split(';')[0].trim() !== 'image/svg+xml') throw new Error('服务没有返回 SVG 火焰图，请确认后端已更新。')
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    try {
      link.href = url
      link.download = `traceforge-${traceId}-flamegraph.svg`
      document.body.append(link)
      link.click()
    } finally {
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw new Error('SVG 导出超时，请检查后端服务并重试。')
    if (error instanceof TypeError) throw new Error('无法导出 SVG，请检查后端连接并重试。')
    throw error
  } finally { window.clearTimeout(timeout) }
}

export async function downloadTraceIncidentReport(traceId: string) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 15000)
  const token = sessionStorage.getItem(TOKEN_KEY)
  try {
    const response = await fetch(`/api/traces/${encodeURIComponent(traceId)}/incident-report?format=markdown`, {
      headers: { 'X-TraceForge-User': userId(), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      signal: controller.signal,
      cache: 'no-store',
    })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      const detail = typeof data?.detail === 'string' ? data.detail : `故障报告下载失败（HTTP ${response.status}）`
      throw new Error(response.status === 401 ? `访问凭证无效或缺失。请在连接设置中填写 API Token。${detail}` : detail)
    }
    const contentType = response.headers.get('Content-Type')?.split(';')[0].trim()
    if (contentType !== 'text/markdown') throw new Error('服务没有返回 Markdown 故障报告，请确认后端已更新并重试。')
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    try {
      link.href = url
      link.download = `traceforge-${traceId}-incident-report.md`
      document.body.append(link)
      link.click()
    } finally {
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw new Error('故障报告下载超时，请检查后端服务并重试。')
    if (error instanceof TypeError) throw new Error('无法下载故障报告，请检查后端连接并重试。')
    throw error
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function downloadTraceComparisonReport(baselineTraceId: string, currentTraceId: string) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 15000)
  const token = sessionStorage.getItem(TOKEN_KEY)
  try {
    const query = new URLSearchParams({ baseline_trace_id: baselineTraceId, current_trace_id: currentTraceId })
    const response = await fetch(`/api/traces/compare/report?${query.toString()}`, {
      headers: { 'X-TraceForge-User': userId(), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      signal: controller.signal,
      cache: 'no-store',
    })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      const detail = typeof data?.detail === 'string' ? data.detail : `对比报告下载失败（HTTP ${response.status}）`
      throw new Error(response.status === 401 ? `访问凭证无效或缺失。请在连接设置中填写 API Token。${detail}` : detail)
    }
    const contentType = response.headers.get('Content-Type')?.split(';')[0].trim()
    if (contentType !== 'text/html') throw new Error('服务没有返回 HTML 对比报告，请确认后端已更新并重试。')
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    try {
      link.href = url
      link.download = `traceforge-comparison-${baselineTraceId.slice(0, 8)}-${currentTraceId.slice(0, 8)}.html`
      document.body.append(link)
      link.click()
    } finally {
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw new Error('对比报告下载超时，请检查后端服务并重试。')
    if (error instanceof TypeError) throw new Error('无法下载对比报告，请检查后端连接并重试。')
    throw error
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function downloadInvestigationExport(id: string, format: 'html' | 'markdown') {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const response = await fetch(`/api/investigations/${encodeURIComponent(id)}/export?format=${format}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const detail = typeof data?.detail === 'string' ? data.detail : `导出失败（HTTP ${response.status}）`
    throw new Error(response.status === 401 ? '访问凭证无效或缺失，请在连接设置中填写 API Token。' : detail)
  }
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = `traceforge-investigation-${id}.${format === 'html' ? 'html' : 'md'}`
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export async function downloadReport(id: string, format: ReportFormat, signal: AbortSignal) {
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal.addEventListener('abort', abort, { once: true })
  if (signal.aborted) controller.abort()
  const timeout = window.setTimeout(abort, 15000)
  try {
    const token = sessionStorage.getItem(TOKEN_KEY)
    const response = await fetch(`/api/runs/${encodeURIComponent(id)}/report?format=${format}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {}, signal: controller.signal,
    })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      const detail = typeof data?.detail === 'string' ? data.detail : `报告下载失败（HTTP ${response.status}）`
      throw new Error(response.status === 401 ? '访问凭证无效或缺失，请在连接设置中填写 API Token。' : detail)
    }
    const contentType = response.headers.get('Content-Type')?.split(';')[0].trim()
    if (contentType !== (format === 'json' ? 'application/json' : 'text/markdown')) {
      throw new Error('服务没有返回预期格式的报告，请确认后端已更新并重试。')
    }
    const blob = await response.blob()
    if (controller.signal.aborted) throw new DOMException('Download aborted', 'AbortError')
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    try {
      link.href = url
      link.download = `traceforge-${id}-report.${format === 'json' ? 'json' : 'md'}`
      document.body.append(link)
      link.click()
    } finally {
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError' && !signal.aborted) {
      throw new Error('报告下载超时，请检查后端服务并重试。')
    }
    if (error instanceof TypeError) throw new Error('无法下载报告，请检查后端连接并重试。')
    throw error
  } finally {
    window.clearTimeout(timeout)
    signal.removeEventListener('abort', abort)
  }
}
