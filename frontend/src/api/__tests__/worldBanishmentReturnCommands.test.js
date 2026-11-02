import { expect, it, vi } from 'vitest'
import { createWorldBanishmentReturnCommands } from '../worldBanishmentReturnCommands'

function setup() {
  const values = new Map()
  const storage = { getItem: id => values.get(id), setItem: (id, value) => values.set(id, value), removeItem: id => values.delete(id) }
  const api = { get: vi.fn().mockResolvedValue({ entries: [], session_revision: 4 }), post: vi.fn().mockResolvedValue({ status: 'completed' }) }
  return { api, storage, commands: createWorldBanishmentReturnCommands(api, () => storage) }
}
it.each(['post', 'get'])('persists concentration operation through %s failure and reload', async fault => {
  const { api, commands, storage } = setup()
  api[fault].mockRejectedValueOnce(new Error('offline'))
  await expect(commands.run('save', 'hero', 'user', 'source', 'end_concentration')).rejects.toThrow('offline')
  const original = api.post.mock.calls[0][1]
  expect(original.operation).toBe('end_concentration')
  const reloaded = createWorldBanishmentReturnCommands(api, () => storage)
  await reloaded.recover('save', 'hero', 'user')
  expect(api.post.mock.calls[1][1]).toEqual(original)
  expect(reloaded.pending('save', 'hero', 'user')).toBeNull()
})
it.each(['post', 'get'])('recovers the exact original request after %s failure and reload', async fault => {
  const { api, commands, storage } = setup()
  api[fault].mockRejectedValueOnce(new Error('offline'))
  await expect(commands.run('save', 'hero', 'user', 'return')).rejects.toThrow('offline')
  const original = api.post.mock.calls[0][1]
  expect(JSON.parse(commands.pending('save', 'hero', 'user'))).toEqual(original)
  const reloaded = createWorldBanishmentReturnCommands(api, () => storage)
  await expect(reloaded.run('save', 'hero', 'user', 'other-return')).rejects.toThrow('原结果')
  await reloaded.recover('save', 'hero', 'user')
  expect(api.post.mock.calls[1][1]).toEqual(original)
  expect(reloaded.pending('save', 'hero', 'user')).toBeNull()
})
it.each([403, 409, 408, 429, 503])('retains only uncertain failures: %s; scopes to controller/save/actor', async status => {
  const { api, commands } = setup()
  api.post.mockRejectedValue(Object.assign(new Error('rejected'), { status }))
  await expect(commands.run('save', 'hero', 'user', 'return')).rejects.toThrow('rejected')
  expect(Boolean(commands.pending('save', 'hero', 'user'))).toBe([408, 429, 503].includes(status))
  for (const args of [['save', 'hero', 'other'], ['other', 'hero', 'user'], ['save', 'other', 'user']]) expect(commands.pending(...args)).toBeNull()
})
it('prevents double clicks and concurrent recovery', async () => {
  const { api, commands } = setup()
  let finish
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const first = commands.run('save', 'hero', 'user', 'return')
  await expect(commands.recover('save', 'hero', 'user')).rejects.toThrow('请稍候')
  expect(api.post).toHaveBeenCalledTimes(1)
  finish({ status: 'completed' })
  await first
})
it('only reads for empty or corrupt drafts', async () => {
  const { api, commands, storage } = setup()
  storage.setItem('world-return:user:save:hero', '{broken')
  expect(commands.pending('save', 'hero', 'user')).toBeNull()
  await commands.recover('save', 'hero', 'user')
  expect(api.post).not.toHaveBeenCalled()
})
it('retains same-page recovery when storage is unavailable', async () => {
  const { api } = setup()
  const commands = createWorldBanishmentReturnCommands(api, () => { throw new Error('storage denied') })
  api.post.mockRejectedValueOnce(new Error('offline'))
  await expect(commands.run('save', 'hero', 'user', 'return')).rejects.toThrow('offline')
  const original = api.post.mock.calls[0][1]
  await commands.recover('save', 'hero', 'user')
  expect(api.post.mock.calls[1][1]).toEqual(original)
})
