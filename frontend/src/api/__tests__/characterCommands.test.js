import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createCharacterCommands } from '../characterCommands'

const snapshot = {
  id: 'hero', session_id: 'campaign', hp_current: 2,
  command_context: { expected_session_revision: 7, combat_id: 'battle', expected_turn_token: '1:0:hero' },
}
const intent = { item_name: 'Healing Potion', target_character_id: 'ally' }

describe('campaign character command recovery', () => {
  beforeEach(() => sessionStorage.clear())

  it('keeps a successful paused activity and resumes the exact original request', async () => {
    const activity = { id: 'activity-1', remaining_seconds: 12 }
    const api = { get: vi.fn().mockResolvedValue(snapshot),
      post: vi.fn().mockResolvedValueOnce({ status: 'awaiting_spell_completion', pending_activity: activity })
        .mockResolvedValue({ status: 'completed', pending_activity: null }) }
    const commands = createCharacterCommands(api)
    const result = await commands.run('hero', 'post', 'know-your-enemy', { target_id: 'world:guard' })
    expect(result.pending_activity).toEqual(activity)
    const original = api.post.mock.calls[0]
    expect(JSON.parse(commands.pending('hero')).activity).toEqual(activity)
    await createCharacterCommands(api).recover('hero')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(commands.pending('hero')).toBeNull()
  })

  it('restores a paused activity from the server on a new device without issuing a fresh intent', async () => {
    const saved = { method: 'patch', path: 'prepared-spells', body: {
      request_id: 'original-request', expected_session_revision: 2, prepared_spells: ['Mage Armor'] },
      activity: { id: 'activity-1', remaining_seconds: 132 } }
    const api = { get: vi.fn().mockResolvedValue({ ...snapshot, pending_activity_command: saved }),
      patch: vi.fn().mockResolvedValue({ status: 'completed' }) }
    const commands = createCharacterCommands(api)
    await commands.read('hero')
    expect(JSON.parse(commands.pending('hero'))).toEqual(saved)
    await commands.recover('hero')
    expect(api.patch).toHaveBeenCalledWith('/characters/hero/prepared-spells', saved.body)
    expect(commands.pending('hero')).toBeNull()
  })

  it('shares passive recovery reads across mounted panels and never sends an action', async () => {
    const saved = { method: 'patch', path: 'prepared-spells', body: { request_id: 'saved' }, activity: { id: 'a' } }
    const api = { get: vi.fn().mockResolvedValue({ ...snapshot, pending_activity_command: saved }), patch: vi.fn() }
    const commands = createCharacterCommands(api)
    await Promise.all([commands.restorePending('hero'), commands.restorePending('hero')])
    expect(api.get).toHaveBeenCalledTimes(1)
    expect(JSON.parse(commands.pending('hero'))).toEqual(saved)
    expect(api.patch).not.toHaveBeenCalled()
  })

  it('keeps pause controls when the response arrives but its fresh character read fails', async () => {
    const activity = { id: 'activity-1', remaining_seconds: 12 }
    const api = { get: vi.fn().mockResolvedValueOnce(snapshot).mockRejectedValueOnce(new Error('read lost')),
      post: vi.fn().mockResolvedValue({ status: 'awaiting_spell_completion', pending_activity: activity }) }
    const commands = createCharacterCommands(api)
    await expect(commands.run('hero', 'post', 'know-your-enemy', {})).rejects.toThrow('read lost')
    expect(JSON.parse(commands.pending('hero')).activity).toEqual(activity)
    api.get.mockResolvedValue(snapshot)
    await commands.recover('hero')
    expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0])
  })

  it('retains activity recovery after cancellation loses its response, then reads the original terminal result', async () => {
    const saved = { method: 'post', path: 'know-your-enemy', body: { request_id: 'original' },
      activity: { id: 'activity-1', remaining_seconds: 12 } }
    sessionStorage.setItem('character-command:hero', JSON.stringify(saved))
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValueOnce(new Error('lost cancel'))
      .mockResolvedValue({ status: 'interrupted', pending_activity: null }) }
    const commands = createCharacterCommands(api)
    await expect(commands.cancelActivity('hero')).rejects.toThrow('lost cancel')
    expect(commands.pending('hero')).toBeTruthy()
    const result = await commands.recover('hero')
    expect(result.status).toBe('interrupted')
    expect(api.post.mock.calls).toEqual([
      ['/characters/hero/activity/cancel', { activity_id: 'activity-1' }],
      ['/characters/hero/know-your-enemy', saved.body],
    ])
    expect(commands.pending('hero')).toBeNull()
  })

  it('persists unbound level-up intent and restores current state after a lost response and reload', async () => {
    const api = { get: vi.fn().mockResolvedValue({ ...snapshot, session_id: null, level: 4 }),
      post: vi.fn().mockRejectedValue(new Error('response lost')) }
    const choices = { expected_level: 3, learned_spells: ['original spell'], use_average_hp: false }
    const commands = createCharacterCommands(api)
    await expect(commands.run('hero', 'post', 'level-up', choices)).rejects.toThrow('response lost')
    const sent = api.post.mock.calls[0]
    expect(sent[1]).toEqual({ ...choices, request_id: expect.any(String) })
    await expect(commands.run('hero', 'post', 'level-up', { expected_level: 4 })).rejects.toThrow('确认待处理操作')
    api.post.mockResolvedValue({ character: { level: 4, hp_current: 20 }, level_up_details: { new_level: 4 } })
    api.get.mockResolvedValue({ ...snapshot, level: 4, hp_current: 3 })
    const result = await createCharacterCommands(api).recover('hero')
    expect(api.post.mock.calls[1]).toEqual(sent)
    expect(result.character_snapshot.hp_current).toBe(3)
    expect(commands.pending('hero')).toBeNull()
  })

  it.each(['use-item', 'second-wind'])('recovers %s after remount using the original request and current character', async path => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValue(new Error('connection lost')) }
    const commands = createCharacterCommands(api)
    const selected = path === 'second-wind' ? {} : intent
    await expect(commands.run('hero', 'post', path, selected)).rejects.toThrow('connection lost')
    const original = api.post.mock.calls[0]
    expect(original[1]).toMatchObject({ ...selected, ...snapshot.command_context, request_id: expect.any(String) })
    api.get.mockResolvedValue({ ...snapshot, hp_current: 1 })
    api.post.mockResolvedValue({ hp_after: 10, turn_state: { action_used: true }, equipment: { gear: [] } })
    const reloaded = createCharacterCommands(api)
    const result = await reloaded.recover('hero')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(result.character_snapshot.hp_current).toBe(1)
    expect(result.turn_state).toBeUndefined()
    expect(reloaded.pending('hero')).toBeNull()
  })

  it('retains the original command when its result arrived but refreshing the character failed', async () => {
    const api = { get: vi.fn().mockResolvedValueOnce(snapshot).mockRejectedValueOnce(new Error('read failed')),
      post: vi.fn().mockResolvedValue({ hp_after: 8 }) }
    const commands = createCharacterCommands(api)
    await expect(commands.run('hero', 'post', 'use-item', intent)).rejects.toThrow('read failed')
    expect(commands.pending('hero')).toBeTruthy()
    api.get.mockResolvedValue({ ...snapshot, hp_current: 8 })
    await commands.recover('hero')
    expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0])
    expect(commands.pending('hero')).toBeNull()
  })

  it('blocks another purchase or item selection until the uncertain command is recovered', async () => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValue(new Error('lost')) }
    const commands = createCharacterCommands(api)
    await expect(commands.run('hero', 'post', 'use-item', intent)).rejects.toThrow('lost')
    await expect(commands.run('hero', 'post', 'shop/buy', { item_name: 'Rope' })).rejects.toThrow('确认待处理操作')
    expect(api.post).toHaveBeenCalledTimes(1)
  })

  it('blocks two clicks before React can render the busy state', async () => {
    let resolve
    const api = { get: vi.fn().mockImplementationOnce(() => new Promise(done => { resolve = done })).mockResolvedValue(snapshot),
      post: vi.fn().mockResolvedValue({}) }
    const commands = createCharacterCommands(api)
    const first = commands.run('hero', 'post', 'use-item', intent)
    await expect(commands.run('hero', 'post', 'use-item', intent)).rejects.toThrow('正在确认')
    resolve(snapshot)
    await first
    expect(api.post).toHaveBeenCalledTimes(1)
  })

  it.each([400, 403, 409, 422])('clears a confirmed %s rejection so the player can refresh and choose again', async status => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValue(Object.assign(new Error('rejected'), { status })) }
    const commands = createCharacterCommands(api)
    await expect(commands.run('hero', 'post', 'use-item', intent)).rejects.toThrow('rejected')
    expect(commands.pending('hero')).toBeNull()
  })

  it.each([408, 429, 500])('retains an uncertain %s response', async status => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValue(Object.assign(new Error('retry'), { status })) }
    const commands = createCharacterCommands(api)
    await expect(commands.run('hero', 'post', 'use-item', intent)).rejects.toThrow('retry')
    expect(commands.pending('hero')).toBeTruthy()
  })

  it('binds combat use to the turn the player clicked, even if the preflight read sees the next turn', async () => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockResolvedValue({}) }
    const commands = createCharacterCommands(api)
    await commands.run('hero', 'post', 'use-item', { ...intent, expected_turn_token: 'old-turn' })
    expect(api.post.mock.calls[0][1].expected_turn_token).toBe('old-turn')
  })

  it('preserves the ground item and clicked cost after a lost pickup response', async () => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValue(new Error('lost response')) }
    const commands = createCharacterCommands(api)
    const selection = { ground_item_id: 'original', allow_action: true, combat_id: 'battle', expected_turn_token: 'clicked-turn' }
    await expect(commands.run('hero', 'post', 'ground-item', selection)).rejects.toThrow('lost response')
    const original = api.post.mock.calls[0]
    expect(original).toEqual(['/characters/hero/ground-item', expect.objectContaining(selection)])
    api.post.mockResolvedValue({})
    await createCharacterCommands(api).recover('hero')
    expect(api.post.mock.calls[1]).toEqual(original)
  })
  it('preserves the exact symbol and shield during a lost-response recovery', async () => {
    const api = { get: vi.fn().mockResolvedValue(snapshot), post: vi.fn().mockRejectedValue(new Error('lost response')) }
    const commands = createCharacterCommands(api)
    const selection = { source: 'gear', item_index: 3, item_snapshot: { name: 'Holy Symbol', instance_id: 'symbol' },
      shield_snapshot: { name: 'Shield', instance_id: 'original-shield' }, placement: 'shield' }
    await expect(commands.run('hero', 'post', 'holy-symbol', selection)).rejects.toThrow('lost response')
    const original = api.post.mock.calls[0]
    api.post.mockResolvedValue({})
    await createCharacterCommands(api).recover('hero')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(original[1]).toEqual(expect.objectContaining(selection))
  })
  it('preserves the chosen physical item and interaction cost across preflight and lost-response recovery', async () => {
    const chosen = { name: 'Dagger', instance_id: 'chosen', equipped: false }
    const api = { get: vi.fn().mockResolvedValue({ ...snapshot,
      equipment: { weapons: [{ ...chosen, instance_id: 'another' }] } }),
      post: vi.fn().mockRejectedValue(new Error('lost response')) }
    const commands = createCharacterCommands(api)
    const selection = { item_name: chosen.name, item_index: 0, item_category: 'weapon',
      item_snapshot: chosen, held: true, allow_action: false, expected_turn_token: 'clicked-turn' }
    await expect(commands.run('hero', 'post', 'held-item', selection)).rejects.toThrow('lost response')
    const original = api.post.mock.calls[0]
    expect(original).toEqual(['/characters/hero/held-item', expect.objectContaining(selection)])
    api.post.mockResolvedValue({ equipment: { weapons: [chosen] } })
    const recovered = await createCharacterCommands(api).recover('hero')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(recovered.character_snapshot.equipment.weapons[0].instance_id).toBe('another')
  })
})
