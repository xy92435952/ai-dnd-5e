import { describe, it, expect, vi } from 'vitest'
import { publishCombatFeedback, subscribeCombatFeedback } from '../combatFeedback'

describe('confirmed battle feedback', () => {
  it('deduplicates the HTTP and WS result and excludes recovered receipts', () => {
    const listener = vi.fn()
    const off = subscribeCombatFeedback(listener)
    publishCombatFeedback('feedback-1', { damage: 7, target_id: 'g', combat_revision: 12 }, { cue: 'hit', recovery: true })
    expect(listener).not.toHaveBeenCalled()
    publishCombatFeedback('feedback-1', { damage: 7, target_id: 'g', combat_revision: 12 }, { cue: 'hit' })
    publishCombatFeedback('feedback-1', { damage: 7, target_id: 'g', combat_revision: 12 }, { cue: 'hit' })
    expect(listener).toHaveBeenCalledTimes(1)
    expect(listener.mock.calls[0][0]).toMatchObject({ text: '命中 −7', targetId: 'g' })
    off()
    publishCombatFeedback('feedback-1', { combat_revision: 13 }, { cue: 'miss' })
    expect(listener).toHaveBeenCalledTimes(1)
  })
  it('allows a silent movement cue and ignores unconfirmed data', () => {
    const listener = vi.fn()
    const off = subscribeCombatFeedback(listener)
    publishCombatFeedback('feedback-2', { entity_positions: { a: { x: 2, y: 2 } } })
    expect(listener).not.toHaveBeenCalled()
    publishCombatFeedback('feedback-2', { type: 'entity_moved', entity_id: 'a', combat_revision: 8 })
    expect(listener.mock.calls[0][0]).toMatchObject({ kind: 'move', targetId: 'a', text: '移动完成' })
    off()
  })
})
