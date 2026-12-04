// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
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

  it('creates an editable case and switches among runnable outputs', async () => {
    const user = userEvent.setup()
    vi.mocked(api).mockResolvedValue(requestCase)
    render(<ReproCaseEditor traceId={requestCase.trace_id} spanId={requestCase.span_id}/>)

    await user.click(screen.getByRole('button', { name: '创建复现用例' }))
    await waitFor(() => expect(api).toHaveBeenCalledWith(`/traces/${requestCase.trace_id}/spans/${requestCase.span_id}/repro-case`, undefined, 'POST'))
    expect(await screen.findByText('503', { selector: 'strong' })).toBeTruthy()
    expect(screen.getByText('content-type', { selector: 'span' })).toBeTruthy()
    expect(screen.getByRole('link', { name: /打开源 trace/ }).getAttribute('href')).toContain(`trace_id=${requestCase.trace_id}`)

    const output = screen.getByRole('textbox', { name: '生成的复现请求' }) as HTMLTextAreaElement
    expect(output.value).toContain('--url-query')
    expect(output.value).toContain('"${API_TOKEN}"')
    expect(output.value).toContain('attempt=1')
    expect(output.value).toContain('attempt=2')

    await user.click(screen.getByRole('button', { name: 'Python' }))
    expect(output.value).toContain('expected_status = 503')
    expect(output.value).toContain('os.environ["API_TOKEN"]')

    await user.click(screen.getByRole('button', { name: 'JSON' }))
    expect(JSON.parse(output.value).query).toHaveLength(2)
    expect(JSON.parse(output.value).response_headers['content-type']).toBe('application/json')
  }, 20000)
})
