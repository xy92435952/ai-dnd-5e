import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
const { useReaction, spellConfirm, spellRoll } = vi.hoisted(() => ({
  useReaction: vi.fn(), spellConfirm: vi.fn(), spellRoll: vi.fn(),
}))
vi.mock('../../api/client', () => ({ gameApi: { useReaction, spellConfirm, spellRoll } }))
import { useCombatSpellFlow } from '../useCombatSpellFlow'
import { useCombatSpecialActions } from '../useCombatSpecialActions'
import { useCombatLog } from '../useCombatLog'

const key = 'combat-spell:session:caster:battle'
const saved = { waiting: true, intent: { caster_id: 'caster', combat_id: 'battle', spell_name: '致病射线' },
  pending: { pending_spell_id: 'cast', caster_id: 'caster', combat_id: 'battle' }, options: {} }
// Public shape of the P3 browser's final rider/Absorb responses. No private saved frame is needed.
function receipt(spell = '致病射线', extra = {}) {
  return { combat_id: 'battle', combat_revision: 3, pending_spell_id: 'cast', log_id: 'final', log_role: 'player',
    narration: `${spell}结算完成`, damage: spell === '致病射线' ? 6 : 4,
    pending_save: false, pending_defense: false, pending_concentration: false,
    pending_after_damage: false, pending_movement: false, reaction_prompt: null,
    caster_state: { entity_id: 'caster', target_id: 'caster' }, caster_turn_state: { action_used: true },
    target_id: 'ward', target_state: { target_id: 'ward', hp_current: spell === '致病射线' ? 94 : 96 }, ...extra }
}
function props(playerId = 'ward') {
  return { sessionId: 'session', playerId, combat: { combat_id: 'battle', combat_revision: 3,
    reaction_pending: false, turn_states: { caster: { action_used: true }, ward: {} } },
    reactionPrompt: { pending_reaction_id: 'choice', reactor_character_id: 'ward', combat_id: 'battle' },
    isProcessing: false, canActThisTurn: true, processingRef: { current: false },
    ...Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState', 'setCombat',
      'setPlayerSpellSlots', 'setClassResources', 'setSelectedTarget', 'setCombatOver', 'showDice',
      'loadCombatSnapshot', 'setReactionPrompt', 'setSmitePrompt', 'setLairActionPrompt',
      'setLegendaryActionPrompt'].map(name => [name, vi.fn()])) }
}
beforeEach(() => { sessionStorage.clear(); vi.resetAllMocks(); sessionStorage.setItem(key, JSON.stringify(saved)) })

it.each(['致病射线', '繁彩球'])('settles %s across the defender selection and preserves one durable result log', async spell => {
  const final = receipt(spell)
  useReaction.mockResolvedValue(final)
  const entry = { id: final.log_id, role: final.log_role, content: final.narration, log_type: 'combat' }
  const other = { ...entry, id: 'older-equal-text-cast' }
  const hook = renderHook(({ actor }) => {
    const log = useCombatLog([other, entry]) // The saved WS/GET row may arrive before HTTP.
    const deps = { ...props(actor), addLog: log.addLog }
    const cast = useCombatSpellFlow(deps)
    const reaction = useCombatSpecialActions({ ...deps, onSpellResolved: cast.onSpellResolved })
    return { ...cast, ...reaction, ...log }
  }, { initialProps: { actor: 'ward' } })
  await act(() => hook.result.current.handleReaction(spell === '致病射线' ? 'decline' : 'absorb_elements'))
  expect(sessionStorage.getItem(key)).toBeNull()
  hook.rerender({ actor: 'caster' })
  expect(hook.result.current.spellNeedsRecovery).toBe(false)
  expect(hook.result.current.spellWaiting).toBe(false)
  expect(hook.result.current.logs.map(row => row.id)).toEqual([other.id, entry.id])
  expect(spellRoll).not.toHaveBeenCalled()
  expect(spellConfirm).not.toHaveBeenCalled()
})

it('does not clear an unfinished or unrelated parent from a reaction receipt', () => {
  const hook = renderHook(() => useCombatSpellFlow(props('caster')))
  const alternatives = [
    { action: 'reaction_prompt', pending_defense: true }, // Shield declined, Absorb remains.
    { pending_save: true }, // Bardic or Indomitable rider remains.
    { pending_concentration: true }, { pending_after_damage: true },
    { banishment_return: { pending_reaction_id: 'return' } },
    { caster_turn_state: { pending_spell: { pending_spell_id: 'cast' } } },
    { pending_spell_id: 'other-cast' }, { combat_id: 'other-battle' },
    { caster_state: { entity_id: 'other-caster' } }, { log_id: null },
  ]
  for (const extra of alternatives) {
    act(() => hook.result.current.onSpellResolved?.(receipt('致病射线', extra)))
    expect(JSON.parse(sessionStorage.getItem(key))).toEqual(saved)
    expect(hook.result.current.spellNeedsRecovery).toBe(true)
  }
  act(() => hook.result.current.onSpellResolved?.(receipt()))
  expect(hook.result.current.spellNeedsRecovery).toBe(false)
})

it('keeps a GET-only reload blocked until the original confirmation supplies its final receipt', async () => {
  const p = props('caster')
  const hook = renderHook(() => useCombatSpellFlow({ ...p, addLog: vi.fn() }))
  expect(hook.result.current.spellWaiting).toBe(true)
  expect(spellConfirm).not.toHaveBeenCalled()
  spellConfirm.mockResolvedValue(receipt())
  await act(() => hook.result.current.handleCastSpell())
  expect(spellConfirm).toHaveBeenCalledWith('session', 'cast', {})
  expect(spellRoll).not.toHaveBeenCalled()
  expect(hook.result.current.spellNeedsRecovery).toBe(false)
  expect(p.setPlayerSpellSlots).not.toHaveBeenCalled()
  expect(p.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
})
