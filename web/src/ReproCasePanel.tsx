import { useMemo, useState } from 'react'
import { ArrowUpRight, Clipboard, Download, EyeOff, Plus, Trash2 } from 'lucide-react'

export type ReproCase = {
  trace_id: string
  span_id: string
  trace_url: string
  method: string
  url: string
  headers: Record<string, string>
  body: string | null
  expected_status: number | null
  response_headers: Record<string, string>
  duration_ms: number | null
  service: string
  name: string
}

type HeaderField = { key: string; value: string }
type Format = 'curl' | 'python' | 'json'
type EditableCase = Omit<ReproCase, 'headers'> & { headers: HeaderField[] }

function shellPart(value: string) {
  const quote = (part: string) => `'${part.replace(/'/g, `'\\''`)}'`
  return value.split(/(\{\{[A-Z_][A-Z0-9_]*\}\}|\$\{[A-Z_][A-Z0-9_]*\})/g).filter(Boolean).map(part => {
    const variable = /^(?:\{\{([A-Z_][A-Z0-9_]*)\}\}|\$\{([A-Z_][A-Z0-9_]*)\})$/.exec(part)
    const name = variable?.[1] || variable?.[2]
    return name ? `"\${${name}}"` : quote(part)
  }).join('') || "''"
}

function pythonPart(value: string) {
  const parts = value.split(/(\{\{[A-Z_][A-Z0-9_]*\}\}|\$\{[A-Z_][A-Z0-9_]*\})/g).filter(Boolean).map(part => {
    const variable = /^(?:\{\{([A-Z_][A-Z0-9_]*)\}\}|\$\{([A-Z_][A-Z0-9_]*)\})$/.exec(part)
    const name = variable?.[1] || variable?.[2]
    return name ? `os.environ[${JSON.stringify(name)}]` : JSON.stringify(part)
  })
  return parts.join(' + ') || "''"
}

export function renderReproCase(value: EditableCase, format: Format) {
  if (format === 'json') {
    return JSON.stringify({ ...value, headers: Object.fromEntries(value.headers.map(header => [header.key, header.value])) }, null, 2)
  }
  if (format === 'curl') {
    const lines = [`curl --include --request ${shellPart(value.method)} --url ${shellPart(value.url)}`]
    value.headers.filter(header => header.key.trim()).forEach(header => lines.push(`  --header ${shellPart(`${header.key}: ${header.value.replace(/\r?\n/g, ' ')}`)}`))
    if (value.body !== null && value.body !== '') lines.push(`  --data-binary ${shellPart(value.body)}`)
    return lines.join(' \\\n')
  }
  const headers = value.headers.filter(header => header.key.trim())
    .map(header => `    ${JSON.stringify(header.key)}: ${pythonPart(header.value)},`).join('\n')
  const body = value.body === null || value.body === '' ? 'None' : `(${pythonPart(value.body)}).encode("utf-8")`
  return [
    'import os',
    'import urllib.error',
    'import urllib.request',
    '',
    `url = ${pythonPart(value.url)}`,
    `headers = {\n${headers}\n}`,
    `body = ${body}`,
    `request = urllib.request.Request(url, data=body, headers=headers, method=${pythonPart(value.method)})`,
    'try:',
    '    with urllib.request.urlopen(request, timeout=30) as response:',
    '        status = response.status',
    '        response_body = response.read().decode("utf-8", errors="replace")',
    'except urllib.error.HTTPError as response:',
    '    status = response.code',
    '    response_body = response.read().decode("utf-8", errors="replace")',
    'print(f"HTTP {status} (expected ' + (value.expected_status ?? 'unknown') + ')")',
    'print(response_body)',
  ].join('\n')
}

function variableName(key: string) {
  const name = key.replace(/[^a-z0-9]+/gi, '_').replace(/^_+|_+$/g, '').toUpperCase()
  return name || 'REQUEST_VALUE'
}

export default function ReproCasePanel({ initial, onClose }: { initial: ReproCase; onClose: () => void }) {
  const [method, setMethod] = useState(initial.method)
  const [url, setUrl] = useState(initial.url)
  const [headers, setHeaders] = useState<HeaderField[]>(Object.entries(initial.headers).map(([key, value]) => ({ key, value })))
  const [body, setBody] = useState(initial.body)
  const [format, setFormat] = useState<Format>('curl')
  const [message, setMessage] = useState('')
  const artifact = useMemo(() => renderReproCase({ ...initial, method, url, headers, body }, format), [initial, method, url, headers, body, format])

  function updateHeader(index: number, changes: Partial<HeaderField>) {
    setHeaders(current => current.map((header, item) => item === index ? { ...header, ...changes } : header))
  }

  async function copyArtifact() {
    try {
      await navigator.clipboard.writeText(artifact)
      setMessage('已复制到剪贴板。')
    } catch {
      setMessage('无法访问剪贴板，请选择代码并手动复制。')
    }
  }

  function downloadArtifact() {
    const blob = new Blob([artifact], { type: format === 'json' ? 'application/json' : 'text/plain' })
    const href = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = href
    link.download = `traceforge-${initial.trace_id.slice(0, 8)}-${initial.span_id}.${format === 'python' ? 'py' : format === 'json' ? 'json' : 'sh'}`
    document.body.append(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(href), 1000)
  }

  return <section className="repro-case-panel" aria-label="复现请求案例">
    <div className="repro-case-heading"><div><span className="eyebrow">REPRO CASE · {initial.service}</span><h4>{initial.method} · {initial.name || initial.url}</h4><a href={initial.trace_url} target="_blank" rel="noreferrer">返回源 trace <ArrowUpRight size={12}/></a></div><button className="link-button" onClick={onClose}>关闭</button></div>
    <div className="repro-case-summary"><span>预期状态 <strong>{initial.expected_status ?? '未记录'}</strong></span><span>耗时 <strong>{initial.duration_ms === null ? '未记录' : `${initial.duration_ms.toFixed(2)} ms`}</strong></span></div>
    <div className="repro-case-response"><strong>捕获的响应头</strong>{Object.entries(initial.response_headers).length ? Object.entries(initial.response_headers).map(([key, value]) => <code key={key}>{key}: {value}</code>) : <span>trace 未记录响应头</span>}</div>
    <div className="repro-case-fields">
      <label>方法<input aria-label="复现请求方法" value={method} onChange={event => setMethod(event.target.value.toUpperCase())}/></label>
      <label className="repro-url-field">URL<input aria-label="复现请求 URL" value={url} onChange={event => setUrl(event.target.value)}/><button type="button" title="将 URL 替换为环境变量" onClick={() => setUrl('${REQUEST_URL}')}>变量</button><button type="button" title="隐藏 URL" onClick={() => setUrl('[REDACTED]')}><EyeOff size={13}/></button></label>
      <div className="repro-header-editor"><div><strong>请求头</strong><button type="button" className="link-button" onClick={() => setHeaders(current => [...current, { key: '', value: '' }])}><Plus size={12}/>添加</button></div>
        {headers.map((header, index) => <div className="repro-header-row" key={index}><input aria-label={`请求头 ${index + 1} 名称`} placeholder="Header" value={header.key} onChange={event => updateHeader(index, { key: event.target.value })}/><input aria-label={`请求头 ${index + 1} 值`} placeholder="Value" value={header.value} onChange={event => updateHeader(index, { value: event.target.value })}/><button type="button" title="脱敏请求头" onClick={() => updateHeader(index, { value: '[REDACTED]' })}><EyeOff size={13}/></button><button type="button" title="使用环境变量" onClick={() => updateHeader(index, { value: `\${${variableName(header.key)}}` })}>变量</button><button type="button" title="删除请求头" onClick={() => setHeaders(current => current.filter((_item, item) => item !== index))}><Trash2 size={13}/></button></div>)}
      </div>
      <label className="repro-body-field">请求体<textarea aria-label="复现请求体" rows={4} value={body || ''} onChange={event => setBody(event.target.value || null)} placeholder="没有捕获请求体"/><span><button type="button" onClick={() => setBody('[REDACTED]')}><EyeOff size={12}/>脱敏</button><button type="button" onClick={() => setBody('${REQUEST_BODY}')}>设为环境变量</button></span></label>
    </div>
    <div className="repro-case-output"><div className="repro-case-output-heading"><label>输出格式<select aria-label="复现格式" value={format} onChange={event => setFormat(event.target.value as Format)}><option value="curl">cURL</option><option value="python">Python</option><option value="json">JSON</option></select></label><div><button type="button" className="button secondary small" onClick={() => void copyArtifact()}><Clipboard size={12}/>复制</button><button type="button" className="button secondary small" onClick={downloadArtifact}><Download size={12}/>下载</button></div></div><pre aria-label="生成的复现请求"><code>{artifact}</code></pre>{message && <span className="repro-case-message" role="status">{message}</span>}</div>
    <p className="repro-case-note">敏感值已默认脱敏；以 <code>{'${ENV_NAME}'}</code> 表示的值会从环境变量读取。运行前请确认请求目标和字段内容。</p>
  </section>
}
