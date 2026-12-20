import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Check, Clipboard, Download, LoaderCircle, Plus, Shield, Trash2 } from 'lucide-react'
import { api } from './api'
import './repro-case.css'

type ReproCase = {
  trace_id: string
  span_id: string
  name?: string
  method: string
  url: string
  headers: Record<string, string>
  query: { name: string; value: string }[]
  body: string
  expected_status: number | null
  request_duration_ms: number
  trace_url: string
  response_headers: Record<string, string>
  formats: { curl: string; python: string; json: string }
}

type ReproCaseEditorProps = { traceId: string; spanId: string }
type CaseField = { key: string; value: string; hidden?: boolean; sensitive?: boolean }
type OutputFormat = 'curl' | 'python' | 'json'

const ENV_PLACEHOLDER = /\$\{([A-Za-z_][A-Za-z0-9_]*)\}/g

function rows(values: Record<string, string>): CaseField[] {
  return Object.entries(values || {}).map(([key, value]) => ({ key, value, sensitive: isSensitiveHeaderName(key) || isSensitiveHeaderValue(value) }))
}

function quoteShell(value: string) {
  const pieces = value.split(ENV_PLACEHOLDER)
  const output: string[] = []
  for (let index = 0; index < pieces.length; index += 1) {
    const piece = pieces[index]
    if (piece === undefined) continue
    if (index % 2 === 1) output.push(`"\${${piece}}"`)
    else if (piece) output.push(`'${piece.replaceAll("'", "'\\''")}'`)
  }
  return output.length ? output.join('') : "''"
}

function pythonValue(value: string) {
  const pieces = value.split(ENV_PLACEHOLDER)
  const output: string[] = []
  for (let index = 0; index < pieces.length; index += 1) {
    const piece = pieces[index]
    if (piece === undefined) continue
    if (index % 2 === 1) output.push(`os.environ[${JSON.stringify(piece)}]`)
    else if (piece) output.push(JSON.stringify(piece))
  }
  return output.length ? output.join(' + ') : "''"
}

function isSensitiveHeaderName(key: string) {
  const normalized = key.trim().replace(/[-_\s]/g, '').toLowerCase()
  return normalized.includes('authorization')
    || normalized === 'auth'
    || /(^|[-_\s])auth($|[-_\s])/i.test(key.trim())
    || ['token', 'secret', 'credential', 'cookie', 'password', 'passwd', 'passphrase', 'apikey', 'privatekey', 'session', 'jwt', 'authentication', 'signature'].some(value => normalized.includes(value))
}

function isSensitiveHeaderValue(value: string) {
  return /\b(?:Bearer|Basic)\s+\S+/i.test(value)
}

function isSensitiveHeader(field: CaseField) {
  return field.sensitive === true || isSensitiveHeaderName(field.key) || isSensitiveHeaderValue(field.value)
}

function isHeaderHidden(field: CaseField) {
  return field.hidden ?? isSensitiveHeader(field)
}

function isEnvironmentPlaceholder(value: string) {
  return /^(?:(?:Bearer|Basic)\s+)?\$\{[A-Za-z_][A-Za-z0-9_]*\}$/i.test(value.trim())
}

function safeHeaderValue(field: CaseField) {
  const { key, value } = field
  if (value === '<REDACTED>' || !value.trim()) return value
  if (!isSensitiveHeader(field)) return sanitizeText(value)
  if (isEnvironmentPlaceholder(value)) return value
  return `\${${fieldName(key)}}`
}

function outputHeaders(fields: CaseField[]) {
  return Object.fromEntries(fields
    .filter(field => field.key.trim() && !isHeaderHidden(field))
    .map(field => [field.key.trim(), safeHeaderValue(field)]))
}

function decodeQueryPart(value: string) {
  try {
    return decodeURIComponent(value.replaceAll('+', ' '))
  } catch {
    return value
  }
}

function safeCredentialValue(key: string, value: string): string {
  if (isSensitiveHeaderName(key) || isSensitiveHeaderValue(value)) {
    if (value === '<REDACTED>' || !value.trim() || isEnvironmentPlaceholder(value)) return value
    return `\${${fieldName(key)}}`
  }
  return sanitizeText(value)
}

function sanitizeQuery(query: string): string {
  return query.split('&').map((part: string): string => {
    const separator = part.indexOf('=')
    if (separator < 0) {
      const decodedValue = decodeQueryPart(part)
      const value = sanitizeText(decodedValue)
      return value === decodedValue ? part : value
    }
    const rawKey = part.slice(0, separator)
    const key = decodeQueryPart(rawKey)
    const originalValue = decodeQueryPart(part.slice(separator + 1))
    const value = safeCredentialValue(key, originalValue)
    return value === originalValue ? part : `${rawKey}=${value}`
  }).join('&')
}

function sanitizeUrl(value: string): string {
  const withSafeUserInfo = value.replace(/((?:[a-z][a-z0-9+.-]*:)?\/\/)([^/?#\s@]+)@/gi, '$1${URL_USERINFO}@')
  const fragmentIndex = withSafeUserInfo.indexOf('#')
  const beforeFragment = fragmentIndex < 0 ? withSafeUserInfo : withSafeUserInfo.slice(0, fragmentIndex)
  const fragment = fragmentIndex < 0 ? '' : withSafeUserInfo.slice(fragmentIndex + 1)
  const queryIndex = beforeFragment.indexOf('?')
  const base = queryIndex < 0 ? beforeFragment : beforeFragment.slice(0, queryIndex)
  const query = queryIndex < 0 ? '' : `?${sanitizeQuery(beforeFragment.slice(queryIndex + 1))}`
  const safeFragment = fragment ? `#${sanitizeQuery(fragment)}` : ''
  return `${base}${query}${safeFragment}`
}

function sanitizeText(value: string): string {
  return sanitizeUrl(value)
    .replace(/\b([A-Za-z0-9_.-]+)\s*[:=]\s*(?:"([^"]*)"|'([^']*)'|([^\r\n,;&}]+))/g, (match: string, key: string, doubleQuoted: string | undefined, singleQuoted: string | undefined, unquoted: string | undefined): string => {
      if (!isSensitiveHeaderName(key)) return match
      const item = (doubleQuoted ?? singleQuoted ?? unquoted ?? '').trim()
      return `${key}=${safeCredentialValue(key, item)}`
    })
    .replace(/\b(Bearer|Basic)\s+(?:"([^"]*)"|'([^']*)'|([^\s"'&,}]+))/gi, (match: string, scheme: string, doubleQuoted: string | undefined, singleQuoted: string | undefined, unquoted: string | undefined): string => {
      const credential = doubleQuoted ?? singleQuoted ?? unquoted ?? ''
      return isEnvironmentPlaceholder(`${scheme} ${credential}`) ? match : '${AUTHORIZATION}'
    })
}

function sanitizeBody(body: string): string {
  if (!body) return body
  try {
    const parsed: unknown = JSON.parse(body)
    const redactJson = (value: unknown, key = ''): unknown => {
      if (key && isSensitiveHeaderName(key)) {
        return safeCredentialValue(key, typeof value === 'string' ? value : JSON.stringify(value))
      }
      if (Array.isArray(value)) return value.map(item => redactJson(item))
      if (value && typeof value === 'object') {
        return Object.fromEntries(Object.entries(value).map(([childKey, childValue]) => [childKey, redactJson(childValue, childKey)]))
      }
      if (typeof value === 'string') return sanitizeText(value)
      return value
    }
    return JSON.stringify(redactJson(parsed))
  } catch {
    const pairs = body.split('&')
    if (pairs.length > 1 && pairs.every(pair => pair.includes('='))) return sanitizeQuery(body)
    return sanitizeText(body)
  }
}

function safeResponseHeaders(headers: Record<string, string>) {
  return Object.fromEntries(rows(headers)
    .filter(field => !isSensitiveHeader(field))
    .map(field => [field.key, sanitizeText(field.value)]))
}

function generateOutput(item: ReproCase, method: string, url: string, headers: CaseField[], query: CaseField[], body: string, format: OutputFormat) {
  const headerValues = outputHeaders(headers)
  const safeUrl = sanitizeUrl(url)
  const queryValues = query.filter(field => field.key.trim()).map(field => ({
    name: field.key.trim(), value: safeCredentialValue(field.key.trim(), field.value),
  }))
  const safeBody = sanitizeBody(body)
  if (format === 'json') {
    return JSON.stringify({
      trace_id: item.trace_id, span_id: item.span_id, method, url: safeUrl,
      headers: headerValues, query: queryValues, body: safeBody, response_headers: safeResponseHeaders(item.response_headers),
      expected_status: item.expected_status, request_duration_ms: item.request_duration_ms,
      trace_url: sanitizeUrl(item.trace_url),
    }, null, 2)
  }
  if (format === 'curl') {
    const lines = [`# Expected HTTP ${item.expected_status ?? 'status not recorded'} · observed ${item.request_duration_ms.toFixed(2)} ms`, `curl --silent --show-error --request ${quoteShell(method)}`]
    for (const [key, value] of Object.entries(headerValues)) lines.push(`  --header ${quoteShell(`${key}: ${value}`)}`)
    for (const field of queryValues) lines.push(`  --url-query ${quoteShell(`${field.name}=${field.value}`)}`)
    if (safeBody) lines.push(`  --data-raw ${quoteShell(safeBody)}`)
    lines.push(quoteShell(safeUrl))
    return lines.join(' \\\n')
  }
  const queryPairs = queryValues.map(field => `    (${JSON.stringify(field.name)}, ${pythonValue(field.value)}),`).join('\n')
  const headerLines = Object.entries(headerValues).map(([key, value]) => `    ${JSON.stringify(key)}: ${pythonValue(value)},`).join('\n')
  const expected = item.expected_status === null ? 'None' : String(item.expected_status)
  return `import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

method = ${JSON.stringify(method)}
url = ${pythonValue(safeUrl)}
# Expected HTTP ${item.expected_status ?? 'status not recorded'} · observed ${item.request_duration_ms.toFixed(2)} ms
query = [
${queryPairs || ''}
]
if query:
    url += ("&" if "?" in url else "?") + urlencode(query)
headers = {
${headerLines || ''}
}
body = ${pythonValue(safeBody)}
request = Request(url, data=body.encode() if body else None, headers=headers, method=method)
try:
    with urlopen(request) as response:
        status = response.status
        print(response.read().decode("utf-8", errors="replace"))
except HTTPError as response:
    status = response.code
    print(response.read().decode("utf-8", errors="replace"))
print(f"HTTP {status}")
expected_status = ${expected}
if expected_status is not None and status != expected_status:
    raise SystemExit(f"Expected HTTP {expected_status}, got {status}")`
}

function fieldName(key: string) {
  const envName = key.toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  return envName || 'VALUE'
}

function downloadText(name: string, value: string) {
  const url = URL.createObjectURL(new Blob([value], { type: 'text/plain;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export default function ReproCaseEditor({ traceId, spanId }: ReproCaseEditorProps) {
  const [item, setItem] = useState<ReproCase | null>(null)
  const [method, setMethod] = useState('')
  const [url, setUrl] = useState('')
  const [headers, setHeaders] = useState<CaseField[]>([])
  const [query, setQuery] = useState<CaseField[]>([])
  const [body, setBody] = useState('')
  const [format, setFormat] = useState<OutputFormat>('curl')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const copiedTimeout = useRef<number | null>(null)
  const output = item ? generateOutput(item, method, url, headers, query, body, format) : ''
  useEffect(() => setCopied(false), [output])
  useEffect(() => () => {
    if (copiedTimeout.current !== null) window.clearTimeout(copiedTimeout.current)
  }, [])

  async function createCase() {
    setBusy(true)
    setError('')
    try {
      const result = await api<ReproCase>(`/traces/${encodeURIComponent(traceId)}/spans/${encodeURIComponent(spanId)}/repro-case`, undefined, 'POST')
      setItem(result)
      setMethod(result.method)
      setUrl(result.url)
      setHeaders(rows(result.headers))
      setQuery(result.query.map(field => ({ key: field.name, value: field.value })))
      setBody(result.body || '')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBusy(false)
    }
  }

  function updateField(setFields: (update: (current: CaseField[]) => CaseField[]) => void, index: number, changes: Partial<CaseField>) {
    setFields(current => current.map((field, position) => {
      if (position !== index) return field
      const updated = { ...field, ...changes }
      return { ...updated, sensitive: field.sensitive === true || isSensitiveHeaderName(updated.key) || isSensitiveHeaderValue(updated.value) }
    }))
  }

  function redactField(setFields: (update: (current: CaseField[]) => CaseField[]) => void, index: number) {
    updateField(setFields, index, { value: '<REDACTED>' })
  }

  function placeholderField(setFields: (update: (current: CaseField[]) => CaseField[]) => void, index: number, key: string) {
    updateField(setFields, index, { value: `\${${fieldName(key)}}`, hidden: false })
  }

  function renderFields(label: string, fields: CaseField[], setFields: (update: (current: CaseField[]) => CaseField[]) => void) {
    return <section className="repro-fields"><h4>{label}</h4>{fields.map((field, index) => <div className="repro-field-row" key={`${label}-${index}`}>
      <input aria-label={`${label} 名称 ${index + 1}`} value={field.key} onChange={event => updateField(setFields, index, { key: event.target.value })} placeholder="字段名"/>
      <input aria-label={`${label} 值 ${index + 1}`} value={field.value} onChange={event => updateField(setFields, index, { value: event.target.value })} placeholder="字段值或 ${ENV_NAME}"/>
      {label === '请求头' && isSensitiveHeader(field) ? <label className="repro-header-visibility"><input type="checkbox" aria-label={`隐藏请求头 ${index + 1}`} checked={isHeaderHidden(field)} onChange={event => updateField(setFields, index, { hidden: event.target.checked })}/><span>隐藏（命令中排除）</span></label> : <span className="repro-header-visibility-placeholder" aria-hidden="true"/>}
      <button type="button" className="repro-icon-action" aria-label={`${label} 字段脱敏 ${index + 1}`} title="替换为脱敏标记" onClick={() => redactField(setFields, index)}><Shield size={13}/></button>
      <button type="button" className="repro-icon-action" aria-label={`${label} 字段环境变量 ${index + 1}`} title="使用环境变量占位符" onClick={() => placeholderField(setFields, index, field.key)}><code>$</code></button>
      <button type="button" className="repro-icon-action" aria-label={`删除${label}字段 ${index + 1}`} title="删除字段" onClick={() => setFields(current => current.filter((_, position) => position !== index))}><Trash2 size={13}/></button>
    </div>)}<button type="button" className="link-button repro-add-field" onClick={() => setFields(current => [...current, { key: '', value: '' }])}><Plus size={13}/>添加字段</button></section>
  }

  if (!item) return <div className="repro-case-start">
    <button type="button" className="button secondary small" disabled={busy} onClick={() => void createCase()}>{busy ? <LoaderCircle size={12} className="spin"/> : <Clipboard size={13}/>}生成重放命令</button>
    {error && <p className="repro-case-error" role="alert">{error}</p>}
  </div>

  const traceHref = `/?view=service_map&trace_id=${encodeURIComponent(item.trace_id)}&span_id=${encodeURIComponent(item.span_id)}#trace-detail`
  const extension = format === 'python' ? 'py' : format === 'json' ? 'json' : 'sh'

  async function copyOutput() {
    try {
      await navigator.clipboard.writeText(output)
      if (copiedTimeout.current !== null) window.clearTimeout(copiedTimeout.current)
      setCopied(true)
      copiedTimeout.current = window.setTimeout(() => {
        setCopied(false)
        copiedTimeout.current = null
      }, 1600)
    } catch {
      setError('无法访问剪贴板，请选择并复制下方内容。')
    }
  }

  return <section className="repro-case-editor" aria-label="HTTP 请求重放">
    <div className="repro-case-heading"><div><span className="eyebrow">HTTP 请求重放</span><h3><strong>{method} {url}</strong></h3></div><a href={traceHref} target="_blank" rel="noreferrer">打开源 trace <ArrowUpRight size={12}/></a></div>
    <div className="repro-case-summary"><span>预期状态 <strong>{item.expected_status ?? '未记录'}</strong></span><span>请求耗时 <strong>{Number.isFinite(item.request_duration_ms) ? `${item.request_duration_ms.toFixed(2)} ms` : '—'}</strong></span><span>来源 span <code>{item.span_id}</code></span></div>
    <div className="repro-case-form">
      <div className="repro-request-line"><label>方法<input aria-label="HTTP 方法" value={method} onChange={event => setMethod(event.target.value.toUpperCase())}/></label><label>URL<input aria-label="请求 URL" value={url} onChange={event => setUrl(event.target.value)}/><div className="repro-body-actions"><button type="button" className="link-button" onClick={() => setUrl('<REDACTED>')}><Shield size={12}/>脱敏 URL</button><button type="button" className="link-button" onClick={() => setUrl('${BASE_URL}')}><code>$</code>改用环境变量</button></div></label></div>
      {renderFields('请求头', headers, setHeaders)}
      {renderFields('查询参数', query, setQuery)}
      <section className="repro-fields"><h4>请求正文</h4><textarea aria-label="请求正文" rows={4} value={body} onChange={event => setBody(event.target.value)} placeholder="请求正文或 ${REQUEST_BODY}"/><div className="repro-body-actions"><button type="button" className="link-button" onClick={() => setBody('<REDACTED>')}><Shield size={12}/>脱敏正文</button><button type="button" className="link-button" onClick={() => setBody('${REQUEST_BODY}')}><code>$</code>改用环境变量</button></div></section>
      <div className="repro-relevant-headers"><h4>相关响应头</h4>{Object.keys(item.response_headers || {}).length ? Object.entries(item.response_headers).map(([key, value]) => <div key={key}><span>{key}</span><code>{value}</code></div>) : <p>trace 中未记录响应头。</p>}</div>
    </div>
    <div className="repro-output-heading"><h4>重放命令</h4><div role="group" aria-label="输出格式" className="repro-format-select">{(['curl', 'python', 'json'] as const).map(value => <button key={value} type="button" aria-pressed={format === value} className={format === value ? 'active' : ''} onClick={() => setFormat(value)}>{value === 'curl' ? 'cURL' : value === 'python' ? 'Python' : 'JSON'}</button>)}</div></div>
    <textarea className="repro-output" aria-label="重放命令" readOnly value={output}/>
    <div className="repro-output-actions"><span>{error && <span className="repro-case-error" role="alert">{error}</span>}</span><button type="button" className="button secondary small" onClick={() => void copyOutput()}>{copied ? <Check size={13}/> : <Clipboard size={13}/>} {copied ? '已复制' : '复制'}</button><button type="button" className="button secondary small" onClick={() => downloadText(`traceforge-repro.${extension}`, output)}><Download size={13}/>下载</button></div>
    <p className="repro-sensitive-note">敏感请求头默认从命令中排除。取消隐藏后会使用环境变量占位符，请在本地设置对应环境变量；编辑请求字段后，复制内容会同步更新。</p>
  </section>
}

