import { expect, it, vi } from 'vitest'
import { createWorldBanishmentSiteCommands } from '../worldBanishmentSiteCommands'

const view = { return_id: 'source', token: 'a'.repeat(64) }
const occupants = [{ id: 'hero', position: { x: 4, y: 3 }, confirmed: true }]
function setup() {
  const values = new Map()
  const storage = { getItem: id => values.get(id), setItem: (id, value) => values.set(id, value), removeItem: id => values.delete(id) }
  const api = { get: vi.fn().mockResolvedValue(view), post: vi.fn().mockResolvedValue({ status: 'reviewed' }) }
  return { api, storage, commands: createWorldBanishmentSiteCommands(api, () => storage) }
}
it('keeps explicit private ruling consent in the original request after reload', async () => {
  const { api, commands, storage } = setup()
  api.post.mockRejectedValueOnce(new Error('offline'))
  await expect(commands.run('save', 'host', view, occupants, undefined, true)).rejects.toThrow('offline')
  const original = api.post.mock.calls[0][1]
  expect(original.allow_private_ruling).toBe(true)
  const reloaded = createWorldBanishmentSiteCommands(api, () => storage)
  await reloaded.recover('save', 'host')
  expect(api.post.mock.calls[1][1]).toEqual(original)
})
it.each(['post', 'refresh', 'refresh-forbidden'])('recovers the exact original attestation after %s fails', async fault => {
  const { api, commands, storage } = setup()
  const refresh = vi.fn().mockResolvedValue(undefined)
  const error = Object.assign(new Error('lost'), fault === 'refresh-forbidden' ? { status: 403 } : {})
  if (fault === 'post') api.post.mockRejectedValueOnce(error)
  else refresh.mockRejectedValueOnce(error)
  await expect(commands.run('save', 'host', view, occupants, refresh)).rejects.toThrow('lost')
  const original = api.post.mock.calls[0][1]
  expect(JSON.parse(commands.pending('save', 'host'))).toEqual(original)
  const reloaded = createWorldBanishmentSiteCommands(api, () => storage)
  await expect(reloaded.run('save', 'host', view, [], refresh)).rejects.toThrow('原结果')
  expect(reloaded.pending('other', 'host')).toBeFalsy()
  expect(reloaded.pending('save', 'other')).toBeFalsy()
  await reloaded.recover('save', 'host', refresh)
  expect(api.post.mock.calls[1][1]).toEqual(original)
  expect(reloaded.pending('save', 'host')).toBeFalsy()
})
it.each([403, 409, 422, 408, 429, 503])('retains only uncertain POST failure %s', async status => {
  const { api, commands } = setup()
  api.post.mockRejectedValue(Object.assign(new Error('failed'), { status }))
  await expect(commands.run('save', 'host', view, occupants)).rejects.toThrow('failed')
  expect(Boolean(commands.pending('save', 'host'))).toBe([408, 429, 503].includes(status))
})
it('prevents concurrent submission and does not POST corrupt recovery', async () => {
  const { api, commands, storage } = setup()
  let finish
  api.post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const first = commands.run('save', 'host', view, occupants)
  await expect(commands.recover('save', 'host')).rejects.toThrow('请稍候')
  finish({ status: 'reviewed' }); await first
  storage.setItem('world-return-site:host:save', '{broken')
  await expect(commands.recover('save', 'host')).rejects.toThrow('不会自动重做')
  expect(api.post).toHaveBeenCalledOnce()
})
it('keeps same-page recovery when storage is unavailable', async () => {
  const { api } = setup()
  const commands = createWorldBanishmentSiteCommands(api, () => { throw new Error('no storage') })
  api.post.mockRejectedValueOnce(new Error('offline'))
  await expect(commands.run('save', 'host', view, occupants)).rejects.toThrow('offline')
  await commands.recover('save', 'host')
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1])
})

it('keeps both explicit consents on a lost response and does not add them to legacy requests', async () => {
  const { api, commands, storage } = setup()
  await commands.run('save', 'host', view, occupants)
  expect(api.post.mock.calls[0][1]).not.toHaveProperty('allow_legacy_repair')
  expect(api.post.mock.calls[0][1]).not.toHaveProperty('allow_private_ruling')
  api.post.mockRejectedValueOnce(new Error('offline'))
  await expect(commands.run('save', 'host', view, occupants, undefined, true, true)).rejects.toThrow('offline')
  const original = api.post.mock.calls[1][1]
  expect(original).toMatchObject({ allow_legacy_repair: true, allow_private_ruling: true })
  const reloaded = createWorldBanishmentSiteCommands(api, () => storage)
  expect(api.post).toHaveBeenCalledTimes(2)
  await reloaded.recover('save', 'host')
  expect(api.post.mock.calls[2][1]).toEqual(original)
})

it('keeps the confirmed translation across reload without extending old commands', async () => {
  const { api, commands, storage } = setup()
  await commands.run('save', 'host', view, occupants)
  expect(api.post.mock.calls[0][1]).not.toHaveProperty('frame_translation')
  api.post.mockRejectedValueOnce(new Error('offline'))
  const offset = { x: -4, y: 3, confirmed: true }
  await expect(commands.run('save', 'host', view, occupants, undefined, false, false, offset)).rejects.toThrow('offline')
  const original = api.post.mock.calls[1][1]
  expect(original.frame_translation).toEqual(offset)
  await createWorldBanishmentSiteCommands(api, () => storage).recover('save', 'host')
  expect(api.post.mock.calls[2][1]).toEqual(original)
})
