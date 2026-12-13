import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AxiosHeaders } from 'axios'
import { OvClientError, ovClient } from '#/shared/api/ov-client'
import type * as OvClientModule from '#/shared/api/ov-client'
import { isProjectFeatureUnavailable, knowledgeItems, listItems, projectApi } from './api'

const request = vi.fn()

vi.mock('#/shared/api/ov-client', async () => {
  const actual = await vi.importActual<typeof OvClientModule>('#/shared/api/ov-client')
  return {
    ...actual,
    ovClient: {
      instance: { request: (...args: unknown[]) => request(...args) },
      getOptions: vi.fn(() => ({ credentialScope: 'data' })),
      getConnection: vi.fn(() => ({ adminApiKey: 'admin-secret' })),
    },
  }
})

beforeEach(() => {
  request.mockReset()
  vi.mocked(ovClient.getOptions).mockReturnValue({ credentialScope: 'data' } as ReturnType<typeof ovClient.getOptions>)
})

describe('projectApi', () => {
  it('uses the shared axios client and unwraps the response envelope', async () => {
    request.mockResolvedValue({
      data: { status: 'ok', result: { items: [{ id: 'p1' }], next_cursor: null } },
      headers: {},
      status: 200,
    })
    const result = await projectApi.list(true)
    expect(result).toEqual({ items: [{ id: 'p1' }], next_cursor: null })
    expect(request).toHaveBeenCalledWith(expect.objectContaining({
      method: 'GET',
      url: '/api/v1/projects',
      params: { include_archived: true },
    }))
  })

  it('uses admin credentials for project writes in control scope', async () => {
    vi.mocked(ovClient.getOptions).mockReturnValue({ credentialScope: 'control' } as ReturnType<typeof ovClient.getOptions>)
    request.mockResolvedValue({ data: { status: 'ok', result: {} }, headers: {}, status: 200 })
    await projectApi.archive('p 1')
    const config = request.mock.calls[0][0] as { headers: AxiosHeaders; url: string }
    expect(config.url).toBe('/api/v1/projects/p%201')
    expect(config.headers.get('X-API-Key')).toBe('admin-secret')
    expect(config.method).toBe('DELETE')
  })

  it('uses the cross-project knowledge search route and preserves scope', async () => {
    request.mockResolvedValue({ data: { status: 'ok', result: { results: [] } }, headers: {}, status: 200 })
    await projectApi.searchKnowledge('p1', { query: 'decision', scopes: ['project', 'shared'] })
    expect(request).toHaveBeenCalledWith(expect.objectContaining({
      method: 'POST',
      url: '/api/v1/knowledge/search',
      data: { query: 'decision', scopes: ['project', 'shared'], project_id: 'p1' },
    }))
  })

  it('sends the distillation idempotency key as an HTTP header', async () => {
    request.mockResolvedValue({ data: { status: 'ok', result: {} }, headers: {}, status: 200 })
    await projectApi.createDistill('p1', {
      kind: 'distill', session_ids: ['s1'], module_id: 'm1', idempotency_key: 'idem-1',
    })
    const config = request.mock.calls[0][0] as { headers: AxiosHeaders }
    expect(config.headers.get('Idempotency-Key')).toBe('idem-1')
  })

  it('requests snapshot file details separately from snapshot metadata', async () => {
    request.mockResolvedValue({ data: { status: 'ok', result: { items: [] } }, headers: {}, status: 200 })
    await projectApi.manifestFiles('p1', 'mfs/1', { limit: 200 })
    expect(request).toHaveBeenCalledWith(expect.objectContaining({
      method: 'GET',
      url: '/api/v1/projects/p1/manifests/mfs%2F1/files',
      params: { limit: 200 },
    }))
  })

  it('normalizes arrays, pages and search result wrappers', () => {
    expect(listItems([{ id: 'p1' }] as never)).toHaveLength(1)
    expect(listItems({ items: [{ id: 'p2' }] } as never)).toHaveLength(1)
    expect(knowledgeItems({ results: [{ uri: 'viking://a' }] })).toHaveLength(1)
  })

  it('treats 404 and 405 as an unavailable optional feature', () => {
    const error = (statusCode: number) => new OvClientError({ code: 'HTTP_ERROR', message: String(statusCode), statusCode })
    expect(isProjectFeatureUnavailable(error(404))).toBe(true)
    expect(isProjectFeatureUnavailable(error(405))).toBe(true)
    expect(isProjectFeatureUnavailable(error(403))).toBe(false)
  })
})
