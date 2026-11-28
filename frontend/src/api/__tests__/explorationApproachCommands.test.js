import { describe, expect, it, vi } from 'vitest'
import { createExplorationApproachCommands } from '../explorationApproachCommands'

const target = { kind: 'world', id: 'lamp' }
const snapshot = { available: true, mode: 'walk', world_tick: 3, session_revision: 4, targets: [] }
function setup() {
  const data = new Map()
  const storage = { getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) }
  const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockResolvedValue({ status: 'moved', elapsed_seconds: 6 }) }
  return { api, storage, commands: createExplorationApproachCommands(api, () => storage) }
}
describe('durable approach commands', () => {
  it('keeps pickup operation on the original retry even when walking is blocked', async () => {
    const { api, commands } = setup()
    api.get.mockResolvedValue({ ...snapshot, disabled_reason: '速度为零' })
    api.post.mockRejectedValueOnce(new Error('lost pickup response'))
    await expect(commands.run('save', 'hero', 'user', target, 'walk', 'collect_part')).rejects.toThrow('lost pickup response')
    const original = api.post.mock.calls[0][1]
    expect(original.operation).toBe('collect_part')
    await commands.recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1][1]).toEqual(original)
  })
  it('submits a later-page target as intent with fresh revision, never coordinates', async () => {
    const { api, commands } = setup()
    await commands.run('save', 'hero', 'user', target, 'crawl')
    expect(api.get.mock.calls[0][0]).toContain('mode=crawl')
    expect(api.post.mock.calls[0][1]).toEqual({ target, mode: 'crawl', character_id: 'hero', request_id: expect.any(String), expected_world_tick: 3, expected_session_revision: 4 })
    expect(commands.pending('save', 'hero', 'user')).toBeNull()
  })
  it.each(['post', 'read'])('keeps exact original command after uncertain %s', async fault => {
    const { api, storage, commands } = setup()
    if (fault === 'post') api.post.mockRejectedValueOnce(new Error('offline'))
    else api.get.mockResolvedValueOnce(snapshot).mockRejectedValueOnce(new Error('offline'))
    await expect(commands.run('save', 'hero', 'user', target)).rejects.toThrow('offline')
    const original = api.post.mock.calls[0][1]
    const reloaded = createExplorationApproachCommands(api, () => storage)
    await expect(reloaded.run('save', 'hero', 'user', target)).rejects.toThrow('原结果')
    api.get.mockResolvedValue({ ...snapshot, world_tick: 20, session_revision: 24 })
    await reloaded.recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1][1]).toEqual(original)
    expect(reloaded.pending('save', 'hero', 'user')).toBeNull()
  })
  it.each([403, 409, 408, 429])('isolates controller drafts and handles rejection %s', async status => {
    const { api, commands } = setup()
    api.post.mockRejectedValue(Object.assign(new Error('rejected'), { status }))
    await expect(commands.run('save', 'hero', 'user', target)).rejects.toThrow('rejected')
    expect(Boolean(commands.pending('save', 'hero', 'user'))).toBe([408, 429].includes(status))
    expect(commands.pending('save', 'hero', 'other')).toBeNull()
    expect(commands.pending('other-save', 'hero', 'user')).toBeNull()
  })
  it('blocks rapid duplicate movement while the original result is pending', async () => {
    const { api, commands } = setup()
    let finish
    api.post.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const first = commands.run('save', 'hero', 'user', target)
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    await expect(commands.run('save', 'hero', 'user', target)).rejects.toThrow('请稍候')
    finish({ status: 'moved' })
    await first
  })
  it('does not submit when unavailable or when merely reading a corrupt draft', async () => {
    const { api, storage, commands } = setup()
    storage.setItem('exploration-approach:user:save:hero', '{broken')
    await commands.recover('save', 'hero', 'user')
    api.get.mockResolvedValue({ ...snapshot, disabled_reason: '等待反应' })
    await expect(commands.run('save', 'hero', 'user', target)).rejects.toThrow('等待反应')
    expect(api.post).not.toHaveBeenCalled()
  })
})


it('persistently sends a Wake command without letting a movement restriction change the operation', async () => {
  const { api, commands } = setup()
  api.get.mockResolvedValue({ ...snapshot, disabled_reason: '当前速度为零' })
  api.post.mockRejectedValueOnce(new Error('lost wake response'))
  await expect(commands.run('save', 'hero', 'user', target, 'walk', 'wake')).rejects.toThrow('lost wake response')
  const original = api.post.mock.calls[0][1]
  expect(original.operation).toBe('wake')
  await commands.recover('save', 'hero', 'user')
  expect(api.post.mock.calls[1][1]).toEqual(original)
})
