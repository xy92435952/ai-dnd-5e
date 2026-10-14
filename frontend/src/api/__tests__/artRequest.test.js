import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { artRequest } from '../artRequest'
import { portraitGenerationApi } from '../portraitGeneration'

beforeEach(() => { localStorage.setItem('token', 'qa-token'); vi.stubGlobal('fetch', vi.fn()) })
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); localStorage.clear() })

it('explains a failed connection and never automatically resubmits generation', async () => {
  fetch.mockRejectedValue(new TypeError('Failed to fetch'))
  await expect(portraitGenerationApi.start({ request_id: 'same-id' })).rejects.toMatchObject({
    message: expect.stringContaining('暂时无法连接游戏服务器'), retryable: true,
  })
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0][0]).toBe('/api/portrait-generation')
  expect(fetch.mock.calls[0][1].headers.Authorization).toBe('Bearer qa-token')
})

it('bounds a stalled request and releases its timer', async () => {
  vi.useFakeTimers()
  fetch.mockImplementation((url, { signal }) => new Promise((resolve, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
  }))
  const rejected = expect(artRequest('/api/portrait-generation')).rejects.toMatchObject({ message: expect.stringContaining('超时') })
  await vi.advanceTimersByTimeAsync(20000)
  await rejected
  expect(vi.getTimerCount()).toBe(0)
})

it('keeps explicit cancellation distinct from a network failure', async () => {
  const controller = new AbortController()
  fetch.mockImplementation((url, { signal }) => new Promise((resolve, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
  }))
  const rejected = expect(artRequest('/api/portrait-generation', { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' })
  controller.abort()
  await rejected
})

it('reports expired authentication without retrying or discarding the character draft', async () => {
  fetch.mockResolvedValue({ ok: false, status: 401, json: async () => ({ detail: 'old token' }) })
  await expect(artRequest('/api/portrait-generation')).rejects.toMatchObject({ status: 401, retryable: false,
    message: expect.stringContaining('登录已过期') })
  expect(localStorage.getItem('token')).toBe('qa-token')
  expect(fetch).toHaveBeenCalledTimes(1)
})
