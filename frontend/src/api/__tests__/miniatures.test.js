import { describe, it, expect, vi } from 'vitest'
import { createMiniatureApi } from '../miniatures'

describe('miniature byte cache', () => {
  it('revalidates cached assets, copies bytes and drops revoked entries', async () => {
    const data = Uint8Array.of(7).buffer
    const api = { get: vi.fn().mockResolvedValue(data) }
    const { miniatureBytes } = createMiniatureApi(api, () => 'owner')
    const first = await miniatureBytes('a')
    new Uint8Array(first)[0] = 0
    api.get.mockResolvedValueOnce(new ArrayBuffer(0))
    expect(new Uint8Array(await miniatureBytes('a'))[0]).toBe(7)
    const options = api.get.mock.lastCall[1]
    expect(options.headers['If-None-Match']).toBe('"a"')
    expect(options.validateStatus(304)).toBe(true)
    expect(options.validateStatus(403)).toBe(false)
    api.get.mockRejectedValueOnce(new Error('forbidden'))
    await expect(miniatureBytes('a')).rejects.toThrow('forbidden')
    await miniatureBytes('a')
    expect(api.get.mock.lastCall[1].headers).toBeUndefined()
  })

  it('evicts LRU entries, clears on account switch and supports abort', async () => {
    let user = 'guest'
    const api = { get: vi.fn().mockResolvedValue(new ArrayBuffer(12)), delete: vi.fn() }
    const { miniatureBytes, deleteMiniature } = createMiniatureApi(api, () => user)
    for (let i = 0; i < 8; i++) await miniatureBytes(i)
    await miniatureBytes(0)
    await miniatureBytes(8)
    await miniatureBytes(1)
    expect(api.get.mock.lastCall[1].headers).toBeUndefined()
    await miniatureBytes(0)
    expect(api.get.mock.lastCall[1].headers).toBeDefined()
    user = 'owner'
    await miniatureBytes(0)
    expect(api.get.mock.lastCall[1].headers).toBeUndefined()
    await deleteMiniature(0)
    await miniatureBytes(0)
    expect(api.get.mock.lastCall[1].headers).toBeUndefined()
    const controller = new AbortController()
    const pending = miniatureBytes(1, controller.signal)
    controller.abort()
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  })
})
