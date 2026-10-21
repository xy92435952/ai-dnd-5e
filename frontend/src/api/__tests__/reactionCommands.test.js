import { describe, expect, it, vi } from 'vitest'
const { post } = vi.hoisted(() => ({ post: vi.fn().mockResolvedValue({}) }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { gameApi } from '../client'

describe('reaction API payload', () => {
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
