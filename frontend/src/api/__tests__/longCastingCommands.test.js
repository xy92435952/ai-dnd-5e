import { describe, expect, it, vi } from 'vitest'
import { createLongCastingCommands } from '../longCastingCommands'

const current = (tick = 0) => ({ character_id: 'hero', known: true,
  clock: { mode: 'exploration', expected_world_tick: tick, combat_id: null, expected_turn_token: null } })
function setup() {
  const data = new Map()
  const storage = { getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) }
  const api = { get: vi.fn().mockResolvedValue(current()), post: vi.fn().mockResolvedValue({ phase: 'casting' }) }
  return { api, storage, commands: createLongCastingCommands(api, () => storage) }
}
const intent = { spell_name: 'Mending', target: { item_id: 'key', break_id: 'split' } }

describe('durable long casting intent', () => {
  it('recovers a search with the original direction and clock after reload', async () => {
    const {api,commands,storage}=setup()
    api.post.mockRejectedValueOnce(new Error('lost search response'))
    await expect(commands.run('save','hero','user','search',{direction:'east'})).rejects.toThrow('lost search')
    const original=api.post.mock.calls[0]
    expect(original[0]).toBe('/game/sessions/save/casting/search')
    expect(original[1]).toMatchObject({direction:'east',expected_world_tick:0})
    expect(original[1]).not.toHaveProperty('target')
    api.get.mockResolvedValue(current(9))
    await createLongCastingCommands(api,()=>storage).recover('save','hero','user')
    expect(api.post.mock.calls[1]).toEqual(original)
  })
  it('restores the exact touch command after response loss and reload', async () => {
    const { api, commands, storage } = setup()
    api.post.mockRejectedValueOnce(new Error('lost touch response'))
    await expect(commands.run('save', 'hero', 'user', 'touch', { target: intent.target })).rejects.toThrow('lost touch')
    const original = api.post.mock.calls[0][1]
    expect(original).not.toHaveProperty('spell_name')
    expect(api.post.mock.calls[0][0]).toBe('/game/sessions/save/casting/touch')
    const reloaded = createLongCastingCommands(api, () => storage)
    expect(reloaded.pending('save', 'hero', 'user')).toBeTruthy()
    await reloaded.recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0])
    expect(reloaded.pending('save', 'hero', 'user')).toBeNull()
  })
  it('previews the selected source and preserves it across response loss and reload', async () => {
    const { api, commands, storage } = setup()
    api.post.mockRejectedValueOnce(new Error('lost'))
    await expect(commands.run('save', 'hero', 'user', 'start', {
      ...intent, learning_source: 'magic_initiate:Wizard', metamagic: 'subtle',
    })).rejects.toThrow('lost')
    expect(api.get).toHaveBeenCalledWith('/game/sessions/save/casting/hero?offset=0&metamagic=subtle&learning_source=magic_initiate%3AWizard')
    const original = api.post.mock.calls[0][1]
    api.get.mockResolvedValue({ ...current(1), learning_source: 'class:Cleric' })
    await createLongCastingCommands(api, () => storage).recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1][1]).toEqual(original)
    expect(original.learning_source).toBe('magic_initiate:Wizard')
  })
  it('recovers the identical Subtle reaction after reload even after the next event has appeared', async () => {
    const { api, commands, storage } = setup()
    const reaction = { casting_id: 'peer', pending_reaction_id: 'event', expected_world_tick: 1 }
    api.get.mockResolvedValue({ ...current(1), reaction })
    api.post.mockRejectedValueOnce(new Error('lost reaction response'))
    await expect(commands.run('save', 'hero', 'user', 'reaction', { ...reaction,
      reaction_type: 'counterspell', spell_slot_level: 3, metamagic: 'subtle' })).rejects.toThrow('lost reaction response')
    const original = api.post.mock.calls[0][1]
    expect(original).toMatchObject({ ...reaction, reaction_type: 'counterspell', spell_slot_level: 3,
      metamagic: 'subtle', character_id: 'hero', request_id: expect.any(String) })
    expect(original.mode).toBeUndefined()
    expect(original.combat_id).toBeUndefined()
    const reloaded = createLongCastingCommands(api, () => storage)
    api.get.mockResolvedValue({ ...current(1), reaction: { ...reaction, pending_reaction_id: 'next' } })
    await reloaded.recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1]).toEqual(['/game/sessions/save/casting/reaction', original])
    expect(reloaded.pending('save', 'hero', 'user')).toBeNull()
  })

  it('rejects a stale reaction before submitting a new command', async () => {
    const { api, commands } = setup()
    api.get.mockResolvedValue({ ...current(1), reaction: { casting_id: 'cast', pending_reaction_id: 'new' } })
    await expect(commands.run('save', 'hero', 'user', 'reaction', {
      casting_id: 'cast', pending_reaction_id: 'old', reaction_type: 'decline', spell_slot_level: null,
    })).rejects.toThrow('反制选择已经变化')
    expect(api.post).not.toHaveBeenCalled()
  })
  it('recovers server progress after a corrupt local draft without inventing a new command', async () => {
    const { api, storage, commands } = setup()
    storage.setItem('long-casting:user:save:hero', '{invalid')
    expect(commands.pending('save', 'hero', 'user')).toBeNull()
    await commands.recover('save', 'hero', 'user')
    expect(api.post).not.toHaveBeenCalled()
  })
  it('retries the identical body after a lost response despite a changed world clock', async () => {
    const { api, commands } = setup()
    api.post.mockRejectedValueOnce(new Error('Network Error'))
    await expect(commands.run('save', 'hero', 'user', 'start', intent)).rejects.toThrow('Network Error')
    const original = api.post.mock.calls[0][1]
    expect(original.expected_world_tick).toBe(0)
    api.get.mockResolvedValue(current(1))
    await commands.recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1][1]).toEqual(original)
    expect(commands.pending('save', 'hero', 'user')).toBeNull()
  })

  it('keeps confirmation pending when the mutation succeeded but the fresh read failed', async () => {
    const { api, commands } = setup()
    api.get.mockResolvedValueOnce(current()).mockRejectedValueOnce(new Error('refresh failed'))
    await expect(commands.run('save', 'hero', 'user', 'start', intent)).rejects.toThrow('refresh failed')
    expect(commands.pending('save', 'hero', 'user')).toBeTruthy()
    await expect(commands.run('save', 'hero', 'user', 'cancel', { casting_id: 'old' })).rejects.toThrow('原结果')
    expect(api.post).toHaveBeenCalledTimes(1)
    await commands.recover('save', 'hero', 'user')
    expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1])
  })

  it('isolates saved intents by user, campaign and actor and clears a definite rejection', async () => {
    const { api, commands } = setup()
    api.post.mockRejectedValueOnce(new Error('lost')).mockRejectedValueOnce(Object.assign(new Error('control changed'), { status: 403 }))
    await expect(commands.run('save', 'hero', 'old-user', 'start', intent)).rejects.toThrow('lost')
    expect(commands.pending('save', 'hero', 'new-user')).toBeNull()
    expect(commands.pending('other-save', 'hero', 'old-user')).toBeNull()
    expect(commands.pending('save', 'peer', 'old-user')).toBeNull()
    await expect(commands.recover('save', 'hero', 'old-user')).rejects.toThrow('control changed')
    expect(commands.pending('save', 'hero', 'old-user')).toBeNull()
  })

  it('refuses a stale casting identity and suppresses rapid duplicate submissions', async () => {
    const { api, commands } = setup()
    api.get.mockResolvedValue({ ...current(4), casting: { casting_id: 'new-cast' } })
    await expect(commands.run('save', 'hero', 'user', 'continue', { casting_id: 'old-cast' })).rejects.toThrow('已经变化')
    expect(api.post).not.toHaveBeenCalled()
    let finish
    api.post.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const first = commands.run('save', 'hero', 'user', 'continue', { casting_id: 'new-cast' })
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledTimes(1))
    await expect(commands.run('save', 'hero', 'user', 'continue', { casting_id: 'new-cast' })).rejects.toThrow('请稍候')
    finish({ phase: 'casting' })
    await first
    expect(api.post).toHaveBeenCalledTimes(1)
  })
})
