// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ReproCaseEditor from './ReproCaseEditor'
import { api } from './api'

vi.mock('./api', () => ({ api: vi.fn() }))

const requestCase = {
  trace_id: 'a'.repeat(32), span_id: 'http-client', method: 'POST', url: 'http://127.0.0.1:9000/demo',
  headers: { authorization: '${API_TOKEN}', 'content-type': 'application/json' },
  query: [{ name: 'attempt', value: '1' }, { name: 'attempt', value: '2' }], body: '{"sku":"SKU-42"}',
  expected_status: 503, request_duration_ms: 28.5, trace_url: '/api/traces/example',
  response_headers: { 'content-type': 'application/json' }, formats: { curl: '', python: '', json: '' },
}

describe('trace repro cases', () => {
  beforeEach(() => { vi.clearAllMocks() })
  afterEach(() => { cleanup() })

  it('creates an editable case and switches among runnable outputs', async () => {
    const user = userEvent.setup()
    vi.mocked(api).mockResolvedValue(requestCase)
    render(<ReproCaseEditor traceId={requestCase.trace_id} spanId={requestCase.span_id}/>)

    await user.click(screen.getByRole('button', { name: '生成重放命令' }))
    await waitFor(() => expect(api).toHaveBeenCalledWith(`/traces/${requestCase.trace_id}/spans/${requestCase.span_id}/repro-case`, undefined, 'POST'))
    expect(await screen.findByText('503', { selector: 'strong' })).toBeTruthy()
    expect(screen.getByText('content-type', { selector: 'span' })).toBeTruthy()
    expect(screen.getByRole('link', { name: /打开源 trace/ }).getAttribute('href')).toContain(`trace_id=${requestCase.trace_id}`)

    const output = screen.getByRole('textbox', { name: '重放命令' }) as HTMLTextAreaElement
    const hideAuthorization = screen.getByRole('checkbox', { name: '隐藏请求头 1' }) as HTMLInputElement
    expect(hideAuthorization.checked).toBe(true)
    expect(screen.getByText('隐藏（命令中排除）')).toBeTruthy()
    expect(output.value).toContain('--url-query')
    expect(output.value).not.toContain('Authorization:')
    expect(output.value).toContain('attempt=1')
    expect(output.value).toContain('attempt=2')

    await user.click(hideAuthorization)
    expect(output.value).toContain('authorization:')
    expect(output.value).toContain('${API_TOKEN}')

    await user.click(screen.getByRole('button', { name: 'Python' }))
    expect(output.value).toContain('expected_status = 503')
    expect(output.value).toContain('os.environ["API_TOKEN"]')

    const authorizationValue = screen.getByRole('textbox', { name: '请求头 值 1' })
    fireEvent.change(authorizationValue, { target: { value: 'Bearer private-secret-42' } })
    expect(output.value).toContain('os.environ["AUTHORIZATION"]')
    expect(output.value).not.toContain('private-secret-42')

    await user.click(screen.getByRole('button', { name: 'JSON' }))
    expect(JSON.parse(output.value).query).toHaveLength(2)
    expect(JSON.parse(output.value).response_headers['content-type']).toBe('application/json')
    expect(JSON.parse(output.value).headers.authorization).toBe('${AUTHORIZATION}')
    expect(output.value).not.toContain('private-secret-42')
    await user.click(hideAuthorization)
    expect(JSON.parse(output.value).headers).not.toHaveProperty('authorization')
  }, 20000)

  it('keeps renamed sensitive headers hidden by default and safely editable', async () => {
    const user = userEvent.setup()
    vi.mocked(api).mockResolvedValue(requestCase)
    render(<ReproCaseEditor traceId={requestCase.trace_id} spanId={requestCase.span_id}/>)

    await user.click(screen.getByRole('button', { name: '生成重放命令' }))
    const headerName = screen.getByRole('textbox', { name: '请求头 名称 1' })
    const headerValue = screen.getByRole('textbox', { name: '请求头 值 1' })
    fireEvent.change(headerValue, { target: { value: 'Bearer private-secret-42' } })
    fireEvent.change(headerName, { target: { value: 'X-Request-Metadata' } })

    const hideHeader = screen.getByRole('checkbox', { name: '隐藏请求头 1' }) as HTMLInputElement
    const output = screen.getByRole('textbox', { name: '重放命令' }) as HTMLTextAreaElement
    expect(hideHeader.checked).toBe(true)
    expect(output.value).not.toContain('private-secret-42')

    await user.click(hideHeader)
    expect(output.value).toContain('X-Request-Metadata: ')
    expect(output.value).toContain('"${X_REQUEST_METADATA}"')
    expect(output.value).not.toContain('private-secret-42')
    await user.click(hideHeader)
    expect(output.value).not.toContain('X-Request-Metadata:')
  }, 20000)

  it('preserves safe Basic placeholders and hides private-key headers by default', async () => {
    const user = userEvent.setup()
    vi.mocked(api).mockResolvedValue({
      ...requestCase,
      headers: {
        authorization: 'Basic ${API_CREDENTIALS}',
        'X-Private-Key': '${X_PRIVATE_KEY}',
        'X-Session': 'opaque-session-credential-91',
      },
    })
    render(<ReproCaseEditor traceId={requestCase.trace_id} spanId={requestCase.span_id}/>)

    await user.click(screen.getByRole('button', { name: '生成重放命令' }))
    const output = screen.getByRole('textbox', { name: '重放命令' }) as HTMLTextAreaElement
    const basicHeader = screen.getByRole('checkbox', { name: '隐藏请求头 1' }) as HTMLInputElement
    const privateKeyHeader = screen.getByRole('checkbox', { name: '隐藏请求头 2' }) as HTMLInputElement
    const sessionHeader = screen.getByRole('checkbox', { name: '隐藏请求头 3' }) as HTMLInputElement
    expect(basicHeader.checked).toBe(true)
    expect(privateKeyHeader.checked).toBe(true)
    expect(sessionHeader.checked).toBe(true)
    expect(output.value).not.toContain('opaque-session-credential-91')
    await user.click(basicHeader)
    expect(output.value).toContain("'authorization: Basic '\"${API_CREDENTIALS}\"")
    expect(output.value).not.toContain('X-Private-Key:')
    await user.click(sessionHeader)
    expect(output.value).toContain("X-Session: '\"${X_SESSION}\"")
    expect(output.value).not.toContain('opaque-session-credential-91')
  }, 20000)

  it('hides X-Authentication credentials from generated commands by default', async () => {
    const user = userEvent.setup()
    const rawCredential = 'local-x-authentication-canary'
    vi.mocked(api).mockResolvedValue({
      ...requestCase,
      headers: { 'X-Authentication': rawCredential },
    })
    render(<ReproCaseEditor traceId={requestCase.trace_id} spanId={requestCase.span_id}/>)

    await user.click(screen.getByRole('button', { name: '生成重放命令' }))

    expect((screen.getByRole('checkbox', { name: '隐藏请求头 1' }) as HTMLInputElement).checked).toBe(true)
    expect((screen.getByRole('textbox', { name: '重放命令' }) as HTMLTextAreaElement).value).not.toContain(rawCredential)
  }, 20000)
})
