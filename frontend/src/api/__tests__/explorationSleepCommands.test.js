import { describe, expect, it, vi } from 'vitest'
import { createExplorationAreaCommands } from '../explorationSleepCommands'

const payload = {
  center: { x: 25, y: 3, z: 5 }, spell_level: 2, resource: 'slot',
  expected_session_revision: 17, expected_world_tick: 4,
}

function fixture() {
  const storage = new Map()
  const accessor = () => ({
    getItem: key => storage.get(key),
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  })
  const api = { post: vi.fn(), get: vi.fn() }
  return { api, accessor, commands: createExplorationAreaCommands(api, accessor) }
}

describe('exploration Sleep commands', () => {
  it('retains one exact paid request through a dropped response and pending Counterspell', async () => {
    const { api, accessor, commands } = fixture()
    api.post.mockRejectedValueOnce(new Error('Lost response'))
      .mockResolvedValueOnce({ status: 'pending_counterspell' }).mockResolvedValueOnce({ status: 'resolved' })
    await expect(commands.cast('game', 'actor', 'user', payload)).rejects.toThrow('Lost response')
    const restored = createExplorationAreaCommands(api, accessor)
    expect(restored.pending('game', 'actor', 'user')).toBe(true)
    expect(restored.pending('game', 'actor', 'observer')).toBe(false)
    expect(() => restored.cast('game', 'actor', 'user', { ...payload, spell_level: 3 })).toThrow('上次施法')
    await restored.recover('game', 'actor', 'user')
    expect(restored.pending('game', 'actor', 'user')).toBe(true)
    await restored.recover('game', 'actor', 'user')
    expect(restored.pending('game', 'actor', 'user')).toBe(false)
    expect(api.post.mock.calls).toEqual(Array(3).fill(api.post.mock.calls[0]))
    expect(api.post.mock.calls[0][1]).toMatchObject({ ...payload, character_id: 'actor' })
  })

  it('clears a definitively rejected stale aim so it can be previewed again', async () => {
    const { api, commands } = fixture()
    api.post.mockRejectedValueOnce(Object.assign(new Error('Stale preview'), { status: 409 }))
    await expect(commands.cast('game', 'actor', 'user', payload)).rejects.toThrow('Stale preview')
    expect(commands.pending('game', 'actor', 'user')).toBe(false)
    expect(api.post).toHaveBeenCalledTimes(1)
  })
})

it('separates Color Spray from a pending Sleep command in the same save', async () => {
  const { api, accessor, commands: sleep } = fixture()
  const spray = createExplorationAreaCommands(api, accessor, 'color-spray')
  const cone = { expected_session_revision: 17, expected_world_tick: 4, spell_level: 2,
    resource: 'slot', direction: '-1_0', include_origin: true }
  api.post.mockResolvedValue({ status: 'pending_counterspell' })
  await sleep.cast('game', 'actor', 'user', payload)
  await spray.cast('game', 'actor', 'user', cone)
  expect(sleep.pending('game', 'actor', 'user')).toBe(true)
  expect(spray.pending('game', 'actor', 'user')).toBe(true)
  expect(spray.pending('game', 'actor', 'observer')).toBe(false)
  expect(api.post.mock.calls[0][0]).toBe('/game/sessions/game/sleep')
  expect(api.post.mock.calls[1][0]).toBe('/game/sessions/game/color-spray')
  const restored = createExplorationAreaCommands(api, accessor, 'color-spray')
  await restored.recover('game', 'actor', 'user')
  expect(api.post.mock.calls[2]).toEqual(api.post.mock.calls[1])
})
