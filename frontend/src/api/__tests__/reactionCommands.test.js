import { describe, expect, it, vi } from 'vitest'
const { post } = vi.hoisted(() => ({ post: vi.fn().mockResolvedValue({}) }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { gameApi } from '../client'

describe('reaction API payload', () => {
  it('keeps evasive footwork optional and bound to reaction movement', async () => {
    const intent = { pendingReactionId: 'move', combatId: 'battle', maneuverMovePath: [{ x: 4, y: 5 }] }
    await gameApi.useReaction('s', 'maneuver_move', null, 'hero', { ...intent, evasiveFootwork: true })
    expect(post.mock.calls.at(-1)[1]).toMatchObject({ evasive_footwork: true, pending_reaction_id: 'move', combat_id: 'battle' })
    await gameApi.useReaction('s', 'maneuver_move', null, 'hero', intent)
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('evasive_footwork')
  })
  it('binds disarm to the original offered object', async () => {
    await gameApi.useReaction('s', 'disarm_attack', 'target', 'hero', {
      pendingReactionId: 'hit', combatId: 'battle', maneuverItemKey: 'weapon:1:digest',
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
      reaction_type: 'disarm_attack', maneuver_item_key: 'weapon:1:digest',
    }))
  })
  it.each([0, 5, 10, 15])('sends an explicit pushing distance of %i feet', async distance => {
    await gameApi.useReaction('s', 'pushing_attack', 'target', 'hero', {
      pendingReactionId: 'push', combatId: 'battle', maneuverDistanceFt: distance,
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
      reaction_type: 'pushing_attack', maneuver_distance_ft: distance,
    }))
  })
  it('keeps a maneuver bound to its request, actor and original turn', async () => {
    const intent = { request_id: 'intent', combat_id: 'battle', character_id: 'fighter', expected_turn_token: '1:0:fighter' }
    await gameApi.maneuver('s', 'rally', 'ally', intent)
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/maneuver', { ...intent, maneuver_name: 'rally', target_id: 'ally' })
  })
  it('sends only the chosen original die identity and keeps old choices unchanged', async () => {
    await gameApi.useReaction('s', 'indomitable', null, 'hero', {
      pendingReactionId: 'save', combatId: 'battle', indomitableDie: 'other',
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
      reaction_type: 'indomitable', indomitable_die: 'other', pending_reaction_id: 'save', combat_id: 'battle',
    }))
    await gameApi.useReaction('s', 'indomitable', null, 'hero', { pendingReactionId: 'save', combatId: 'battle' })
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('indomitable_die')
  })
})
