import { describe, it, expect, vi } from 'vitest'
import { createElement } from 'react'
import { render } from '@testing-library/react'
import CombatStage from '../../components/combat/CombatStage'
import { publishCombatFeedback, subscribeCombatFeedback } from '../combatFeedback'

describe('confirmed battle feedback', () => {
  it('keeps the recorded split Missile total global instead of damaging the shielded token', () => {
    // Relevant public fields from the P143 real Shield response (server-events line 68).
    const caster = 'f698c7fa-3240-6a08-e2be-5f8ce9894ff1'
    const ward = '4f05ecde-32c6-be2d-38db-ce6ce0fc3841'
    const enemy = 'missile-target'
    const result = { combat_revision: 3, damage: 8, target_id: ward,
      target_state: { target_id: ward, damage: 0, hp_current: 100 },
      target_results: [
        { target_id: ward, damage: 0, hp_current: 100, spell_blocked: true, blocked_by: 'shield' },
        { target_id: enemy, damage: 8, hp_current: 92 },
      ] }
    const listener = vi.fn()
    const off = subscribeCombatFeedback(listener)
    try {
      publishCombatFeedback('feedback-missile-recorded', result, { cue: 'hit' })
      const feedback = listener.mock.calls[0][0]
      const props = { viewWidth: 3, viewHeight: 1, cam: { x0: 0, y0: 0 },
        walls: new Set(), hazards: new Set(), objectives: new Set(), threatCells: new Set(),
        aoeCells: { center: null, ring: new Set() }, floats: [], turnState: {},
        playerId: caster, currentTurnCharacterId: caster,
        entityPositions: { [caster]: { x: 0, y: 0 }, [ward]: { x: 1, y: 0 }, [enemy]: { x: 2, y: 0 } },
        entities: { [caster]: { name: 'Caster', hp_current: 100, hp_max: 100 },
          [ward]: { name: 'Shield ward', hp_current: 100, hp_max: 100 },
          [enemy]: { name: 'Enemy', hp_current: 92, hp_max: 100, is_enemy: true } } }
      const view = render(createElement(CombatStage, { ...props, feedback }))
      expect(view.container.querySelector('.battle-action-feedback')).toHaveTextContent('命中 −8')
      expect(view.container.querySelectorAll('.token-action-feedback')).toHaveLength(0)
      expect(feedback.targetId).toBe('')
      expect(result.target_results.map(target => target.damage)).toEqual([0, 8])

      // Single-target results still show their own damage on that target.
      publishCombatFeedback('feedback-missile-recorded', { combat_revision: 4, damage: 8,
        target_id: enemy, target_results: [result.target_results[1]] }, { cue: 'hit' })
      view.rerender(createElement(CombatStage, { ...props, feedback: listener.mock.calls[1][0] }))
      expect(view.container.querySelectorAll('.token-action-feedback')).toHaveLength(1)
      expect(view.container.querySelector(`[data-entity-id="${enemy}"] .token-action-feedback`))
        .toHaveTextContent('命中 −8')
    } finally {
      off()
    }
  })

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
