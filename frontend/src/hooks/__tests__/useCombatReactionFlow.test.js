import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
const { useReaction } = vi.hoisted(() => ({ useReaction: vi.fn() }))
vi.mock('../../api/client', () => ({ gameApi: { useReaction } }))
import { useCombatReactionFlow } from '../useCombatReactionFlow'
import { useCombatLog } from '../useCombatLog'
import { mergeCombatSessionLogs } from '../../utils/combatSession'

it.each([['bardic_spell_save', 6, 4], ['indomitable', 20, 17], ['decline', null, null]])(
  'shows only the chosen control damage save die (%s)', async (type, faces, value) => {
    sessionStorage.clear()
    useReaction.mockReset().mockResolvedValueOnce({
      reaction_resolved: true,
      reaction_effect: { type: 'condition_damage_save_choice', save: {
        bardic_inspiration: { die: 'd6', roll: 4 },
        indomitable: { rolled_result: 17 },
      } },
    })
    const prompt = { trigger: 'spell_save', pending_reaction_id: 'control-damage', combat_id: 'battle',
      reactor_character_id: 'hero', target_id: 'hero', damage_applied: true, applied_damage: 3 }
    const deps = props({ reactionPrompt: prompt })
    const { result } = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => result.current.handleReaction(type, 'hero', 'hero'))
    expect(useReaction).toHaveBeenCalledWith('session', type, 'hero', 'hero',
      { pendingReactionId: 'control-damage', combatId: 'battle' })
    if (faces) {
      expect(deps.showDice).toHaveBeenCalledTimes(1)
      expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', faces, result: value }))
    } else {
      expect(deps.showDice).not.toHaveBeenCalled()
    }
  },
)

it.each(['snapshot-first', 'response-first'])('keeps one durable end-save log after a lost response (%s)', async order => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'end-save',
    reactor_character_id: 'hero', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('indomitable', 'hero', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const entry = { id: 'persisted-end-save', role: 'system', content: '豁免成功，另一来源仍存在。',
    log_type: 'combat', dice_result: { type: 'condition_end_save', ended: true } }
  const older = { ...entry, id: 'older-equal-text-save' }
  useReaction.mockResolvedValue({ end_save_logs: [entry], narration: entry.content })
  const deps = props({ reactionPrompt: null })
  const { result } = renderHook(() => {
    const log = useCombatLog(order === 'snapshot-first' ? [older, entry] : [older])
    const reaction = useCombatReactionFlow({ ...deps, addLog: log.addLog })
    return { ...log, ...reaction }
  })
  expect(result.current.reactionRetryPending).toBe(true)
  await act(async () => result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  // An older equal-text action survives; a late snapshot must not erase the new one.
  if (order === 'response-first') act(() => result.current.setLogs(logs => mergeCombatSessionLogs([older], logs)))
  expect(result.current.logs.map(log => log.id)).toEqual([older.id, entry.id])
  act(() => result.current.setLogs(logs => mergeCombatSessionLogs([older, entry], logs)))
  act(() => result.current.addLog(entry)) // The same WS notification can arrive later.
  expect(result.current.logs).toEqual([older, entry])
  expect(result.current.reactionRetryPending).toBe(false)
})

it.each(['contact', 'target', 'arrival', 'private-target', 'complete'])('restores a Ready caster contact save without replaying either injury (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'ready-contact',
    reactor_character_id: 'hero', combat_id: 'battle', damage_applied: true, applied_damage: 5 }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('indomitable', 'hero', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const waiting = phase !== 'complete'
  const next = waiting && phase !== 'private-target' ? { trigger: 'failed_saving_throw',
    pending_reaction_id: phase, reactor_character_id: phase === 'contact' ? 'hero' : 'ally', combat_id: 'battle' } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_movement: waiting,
    pending_save: waiting, pending_concentration: ['contact', 'target', 'private-target'].includes(phase),
    reaction_prompt: next, remaining_slots: { '3rd': 1 }, damage: 9,
    actor_state: { target_id: 'hero', hp_current: 95 },
    target_state: { target_id: 'ally', hp_current: 96, retaliation: { damage: 5, target_id: 'hero' } },
    dice_result: { type: 'ready_action', damage: 9 }, reaction_effect: { concentration_check: { broke: false } } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.setPlayerSpellSlots).toHaveBeenCalledWith({ '3rd': 1 })
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !waiting })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['damage', 'concentration', 'arrival', 'private-arrival', 'complete'])('restores a Ready mitigation command across later choices (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'incoming_attack', resolution_stage: 'before_damage',
    pending_reaction_id: 'ready-mitigation', reactor_character_id: 'hero', attacker_id: 'mage', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('absorb_elements', 'mage', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const waiting = phase !== 'complete'
  const next = waiting && phase !== 'private-arrival' ? { trigger: phase === 'damage' ? 'incoming_attack' : 'failed_saving_throw',
    pending_reaction_id: phase, reactor_character_id: 'hero', combat_id: 'battle' } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_movement: waiting,
    pending_save: waiting, pending_defense: phase === 'damage', pending_concentration: phase === 'concentration',
    reaction_prompt: next, damage: 3, target_new_hp: 97, dice_result: { type: 'ready_action', damage: 3 },
    reaction_effect: { damage_type: 'fire', damage_prevented: 3, slot_used: '1st' } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !waiting })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['rebuke-save', 'private-save', 'arrival', 'complete'])('restores a Ready injury reaction without casting twice (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'incoming_attack', resolution_stage: 'after_damage',
    pending_reaction_id: 'ready-injury', reactor_character_id: 'hero', attacker_id: 'mage', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('hellish_rebuke', 'mage', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const waiting = phase !== 'complete'
  const next = waiting && phase !== 'private-save' ? { trigger: 'failed_saving_throw',
    pending_reaction_id: phase, reactor_character_id: 'hero', combat_id: 'battle' } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_movement: waiting,
    pending_save: waiting, pending_after_damage: phase.includes('save'), reaction_prompt: next,
    damage: 12, target_new_hp: 88, dice_result: { type: 'ready_action', damage: 12 },
    reaction_effect: { reaction_type: 'hellish_rebuke', target_id: 'mage', damage: 6 } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !waiting })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['concentration', 'arrival', 'private-arrival', 'complete'])('restores a paid Ready damage choice after disconnection (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'ready-damage-check',
    reactor_character_id: 'hero', combat_id: 'battle', damage_applied: true, applied_damage: 12 }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('decline'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const waiting = phase !== 'complete'
  const next = waiting && phase !== 'private-arrival' ? { trigger: 'failed_saving_throw',
    pending_reaction_id: phase, reactor_character_id: 'hero', combat_id: 'battle' } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_movement: waiting,
    pending_save: waiting, pending_concentration: phase === 'concentration', reaction_prompt: next,
    damage: 12, target_new_hp: 88, dice_result: { type: 'ready_action', damage: 12 },
    banishment_return: { pending_reaction_id: phase.includes('arrival') ? 'arrival-check' : null } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('indomitable'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !waiting })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['arrival', 'private-arrival', 'next-ray', 'complete'])('recovers a Ready spell release through arrivals (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'readied_spell', pending_reaction_id: 'release-rays',
    reactor_character_id: 'hero', target_id: 'enemy', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('ready_spell', 'enemy', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const waiting = phase !== 'complete'
  const next = phase === 'arrival' || phase === 'next-ray' ? {
    trigger: phase === 'arrival' ? 'failed_saving_throw' : 'incoming_attack',
    pending_reaction_id: phase, reactor_character_id: 'hero', combat_id: 'battle',
  } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, return_movement: true,
    pending_movement: waiting, pending_save: waiting, reaction_prompt: next,
    ready_action_results: [{ action_type: 'spell', awaiting_return: phase.includes('arrival'), damage: waiting ? 6 : 18 }],
    banishment_return: { pending_reaction_id: phase.includes('arrival') ? 'arrival-choice' : null } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !waiting })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['arrival', 'concentration', 'continue', 'complete'])('recovers an AI spell choice after remount (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'ai-spell-check',
    reactor_character_id: 'hero', combat_id: 'battle', damage_applied: true, applied_damage: 12 }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('decline'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const waiting = phase === 'arrival' || phase === 'concentration'
  const next = waiting ? { trigger: 'failed_saving_throw', pending_reaction_id: 'next-choice',
    reactor_character_id: 'hero', combat_id: 'battle' } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, return_spell: true, ai_return: true,
    ai_turn_resumable: phase === 'continue', ai_return_complete: phase === 'complete',
    pending_save: waiting, pending_concentration: phase === 'concentration', reaction_prompt: next,
    banishment_return: { pending_reaction_id: phase === 'arrival' ? 'next-choice' : null } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('indomitable'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !waiting })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['return', 'push', 'done'])('recovers AI push arrivals without advancing an unresolved parent (%s)', async phase => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'ai-push-arrival',
    reactor_character_id: 'hero', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('decline'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const next = phase === 'return' ? { pending_reaction_id: 'arrival-ready', reactor_character_id: 'hero' } : null
  useReaction.mockResolvedValue({ reaction_resolved: true, attack_roll_resumed: true,
    ai_return: true, ai_turn_resumable: phase === 'done',
    pending_save: phase === 'return', pending_movement: phase === 'push', pending_pushing: phase === 'push',
    reaction_prompt: next, banishment_return: { pending_reaction_id: phase === 'return' ? 'arrival-ready' : null },
    maneuver_effect: { name: 'pushing', distance_ft: phase === 'done' ? 15 : 5 } })
  const deps = props({ reactionPrompt: prompt })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: phase === 'done' })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each([[true, false], [false, false], [true, true], [false, true]])('keeps a route paused during return consequences (visible=%s, reaction=%s)', async (visible, reaction) => {
  sessionStorage.clear()
  const next = visible ? { pending_reaction_id: 'return-ready', reactor_character_id: 'hero' } : null
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'return-hazard',
    reactor_character_id: 'hero', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('decline'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  useReaction.mockResolvedValue({ reaction_resolved: true, [reaction ? 'return_reaction_movement' : 'return_movement']: true, pending_movement: true,
    reaction_prompt: next, banishment_return: { pending_reaction_id: 'return-ready' },
    ...(reaction ? { reaction_movement_result: { actor_id: 'ally', to: { x: 6, y: 5 }, cost_ft: 0 } }
      : { movement_result: { entity_id: 'ally', x: 6, y: 5, movement_used: 0 } }) })
  const deps = props({ reactionPrompt: prompt })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it.each(['bardic_reaction_save', 'indomitable', 'absorb_elements', 'cutting_words_damage', 'hellish_rebuke', 'shield', 'magic_missile'])('retries the original %s after absence without animating unspent dice', async variant => {
  const kind = variant === 'magic_missile' ? 'shield' : variant
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const defending = ['absorb_elements', 'cutting_words_damage'].includes(kind)
  const unpaid = kind === 'hellish_rebuke'
  const savedSpell = kind === 'shield'
  const prompt = { trigger: variant === 'magic_missile' ? 'magic_missile' : defending || unpaid || savedSpell ? 'incoming_attack' : kind === 'indomitable' ? 'failed_saving_throw' : 'reaction_saving_throw',
    resolution_stage: savedSpell ? 'before_hit_confirmation' : unpaid ? 'after_damage' : defending ? 'before_damage' : 'before_save_effect',
    pending_reaction_id: 'rebuke-choice', combat_id: 'battle', reactor_character_id: 'hero', target_id: defending || unpaid || savedSpell ? 'caster' : 'hero' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction(kind))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const cancelled = { type: 'reaction', reaction_type: 'hellish_rebuke', cancelled: true,
    cancellation_reason: 'participant_absent', damage_dealt: 0,
    ...(unpaid ? { cast_not_started: true } : { damage_roll: { total: 10, rolls: [6, 4] } }) }
  const effect = savedSpell ? { cancelled: true, cancelled_action: 'spell_hit', cancellation_reason: 'participant_absent', damage_dealt: 0 }
    : defending ? { incoming_attack: { cancelled: true, damage: 0, damage_before_reaction: 5 } } : cancelled
  const resources = { indomitable_remaining: 1, bardic_inspiration: { die: 'd6', uses_remaining: 1 } }
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_save: false, pending_movement: false,
    reaction_prompt: null, dice_roll: null, reaction_effect: effect, dice_result: effect,
    narration: unpaid ? '斥责未发动，此前伤害保留。' : '地狱斥责已取消，已付反应和法术位保留。',
    actor_state: { target_id: 'hero', hp_current: 30, class_resources: resources } })
  const deps = props({ reactionPrompt: { ...prompt, cancellation_reason: 'participant_absent',
    cancelled_action: savedSpell ? 'spell_hit' : unpaid ? 'reaction_spell_unpaid' : 'reaction_spell', options: [] } })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleCancelReaction(deps.reactionPrompt))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(restored.result.current.reactionRetryPending).toBe(false)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.setClassResources).toHaveBeenCalledWith(resources)
  expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ dice_result: effect }))
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
})

it.each(['incoming', 'active', 'ray', 'replacement'])('recovers an obsolete concentration close without another die or cost (%s)', async source => {
  const active = source === 'active'
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'old-concentration',
    combat_id: 'battle', reactor_character_id: 'hero', target_id: 'hero', options: [],
    cancelled_action: 'concentration', cancellation_reason: source === 'replacement' ? 'concentration_replaced' : 'participant_absent',
    ...(source === 'ray' ? { damage_applied: true, applied_damage: 10, ray_progress: { current: 2, total: 3 } } : {}),
  }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleCancelReaction(prompt))
  const original = useReaction.mock.calls[0]
  expect(original.slice(0, 4)).toEqual(['session', 'decline', 'hero', 'hero'])
  expect(first.result.current.reactionRetryPending).toBe(true)
  first.unmount()
  const check = { type: 'concentration', cancelled: true, cancellation_reason: 'participant_absent', d20: 1 }
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_save: false, reaction_prompt: null,
    attack_roll_resumed: active, narration: '关闭旧豁免，保留已结算伤害，不消耗不屈。',
    concentration_check: check, dice_result: check,
    actor_state: { target_id: 'hero', hp_current: 17, concentration: 'Haste', class_resources: { indomitable_remaining: 1 } } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('indomitable'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(restored.result.current.reactionRetryPending).toBe(false)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 1 })
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
  expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ dice_result: check }))
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !active })
})

it.each([
  ['readied_spell', undefined, undefined, 'ready_spell', 'ready_spell_target_ids', 'readySpellTargetIds'],
  ['fall_damage', undefined, undefined, 'feather_fall', 'feather_fall_target_ids', 'featherFallTargetIds'],
  ['fall_damage', 'subtle', undefined, 'feather_fall', 'feather_fall_target_ids', 'featherFallTargetIds'],
  ['fall_damage', 'subtle', 'magic_initiate', 'feather_fall', 'feather_fall_target_ids', 'featherFallTargetIds'],
])('keeps original %s targets, mode (%s), and source (%s) after a lost response', async (trigger, metamagic, source, type, wireKey, optionKey) => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({
    reaction_resolved: true, reaction_prompt: null })
  const deps = props({ reactionPrompt: { trigger, pending_reaction_id: 'release',
    reactor_character_id: 'hero', target_id: 'mover', combat_id: 'battle' } })
  const selected = ['mover', 'other']
  const first = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => first.result.current.handleReaction(type, 'mover', 'hero', {
    [wireKey]: selected, ...(metamagic ? { metamagic, spell_slot_level: 1 } : {}),
    ...(source ? { feather_fall_source: source } : {}),
  }))
  selected.push('changed-after-click')
  const original = useReaction.mock.calls[0]
  expect(original.at(-1)[optionKey]).toEqual(['mover', 'other'])
  expect(original.at(-1).metamagic).toBe(metamagic)
  expect(original.at(-1).featherFallSource).toBe(source)
  expect(original.at(-1).spellSlotLevel).toBe(metamagic && !source ? 1 : undefined)
  first.unmount()
  const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
  await act(async () => metamagic
    ? restored.result.current.handleReaction(type, 'mover', 'hero', { [wireKey]: ['different'] })
    : restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

function props(overrides = {}) {
  return { sessionId: 'session', userId: 'host-account', playerId: 'hero', combat: { combat_id: 'battle' },
    reactionPrompt: { trigger: 'incoming_attack', pending_reaction_id: 'event', reactor_character_id: 'hero', attacker_id: 'enemy' },
    isProcessing: false, processingRef: { current: false }, setIsProcessing: vi.fn(),
    setError: vi.fn(), setReactionPrompt: vi.fn(), setPlayerSpellSlots: vi.fn(),
    setTurnState: vi.fn(), setClassResources: vi.fn(), setCombat: vi.fn(), setCombatOver: vi.fn(),
    setLairActionPrompt: vi.fn(), setLegendaryActionPrompt: vi.fn(),
    loadCombatSnapshot: vi.fn().mockResolvedValue({}), showDice: vi.fn(), addLog: vi.fn(), ...overrides }
}

describe('automatic AI reaction integration', () => {
  beforeEach(() => { sessionStorage.clear(); useReaction.mockReset() })
  const automatic = { trigger: 'melee_attack_missed', automatic_reaction: 'riposte',
    pending_reaction_id: 'ai-event', reactor_character_id: 'ally', target_id: 'enemy', combat_id: 'battle' }
  it('dispatches the server choice through the regular persisted command', async () => {
    useReaction.mockResolvedValue({ reaction_resolved: true, reaction_prompt: null })
    const deps = props({ reactionPrompt: automatic })
    renderHook(() => useCombatReactionFlow(deps))
    await waitFor(() => expect(deps.loadCombatSnapshot).toHaveBeenCalled())
    expect(useReaction).toHaveBeenCalledTimes(1)
    expect(useReaction).toHaveBeenCalledWith('session', 'riposte', 'enemy', 'ally', {
      pendingReactionId: 'ai-event', combatId: 'battle', automaticReaction: true })
  })
  it('remount retries the same automatic command after a lost response', async () => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: automatic })))
    await waitFor(() => expect(first.result.current.reactionRetryPending).toBe(true))
    const original = useReaction.mock.calls[0]
    first.unmount()
    useReaction.mockResolvedValue({ reaction_resolved: true, reaction_prompt: null })
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await waitFor(() => expect(restored.result.current.reactionRetryPending).toBe(false))
    expect(useReaction.mock.calls[1]).toEqual(original)
  })
  it('leaves the guest defense prompt for a human after an automatic riposte', async () => {
    const guest = { trigger: 'ally_attack_declared', reactor_character_id: 'guard', pending_reaction_id: 'guard-event' }
    useReaction.mockResolvedValue({ reaction_resolved: true, pending_movement: true,
      awaiting_attack: true, reaction_prompt: guest })
    const deps = props({ reactionPrompt: automatic })
    const hook = renderHook(value => useCombatReactionFlow(value), { initialProps: deps })
    await waitFor(() => expect(deps.setReactionPrompt).toHaveBeenCalledWith(guest))
    hook.rerender({ ...deps, reactionPrompt: guest })
    expect(useReaction).toHaveBeenCalledTimes(1)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
})

describe('reaction command lifecycle', () => {
  it('recovers the original Agathys choice without accepting automatically or replacing it with decline', async () => {
    sessionStorage.clear()
    useReaction.mockReset().mockRejectedValueOnce(new Error('lost response'))
    const prompt = { trigger: 'temporary_hp_choice', pending_reaction_id: 'agathys-1', combat_id: 'battle',
      reactor_character_id: 'hero', target_id: 'hero' }
    const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
    expect(useReaction).not.toHaveBeenCalled()
    expect(first.result.current.reactionNeedsRecovery).toBe(true)
    await act(async () => first.result.current.handleReaction('temporary_hp_replace'))
    const original = useReaction.mock.calls[0]
    expect(first.result.current.reactionRetryPending).toBe(true)
    first.unmount()
    useReaction.mockResolvedValue({ reaction_resolved: true, reaction_prompt: null })
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    expect(restored.result.current.reactionRecoveryPrompt).toEqual(prompt)
    await act(async () => restored.result.current.handleReaction('decline'))
    expect(useReaction.mock.calls[1]).toEqual(original)
    expect(original).toEqual(['session', 'temporary_hp_replace', 'hero', 'hero', {
      pendingReactionId: 'agathys-1', combatId: 'battle' }])
    expect(restored.result.current.reactionRetryPending).toBe(false)
  })
  it('retries the original Rally pool choice after remount despite a changed selection', async () => {
    sessionStorage.clear()
    useReaction.mockReset().mockRejectedValueOnce(new Error('lost response'))
    const prompt = { trigger: 'temporary_hp_choice', pending_reaction_id: 'rally-1', combat_id: 'battle',
      reactor_character_id: 'hero', target_id: 'fighter' }
    const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
    await act(async () => first.result.current.handleReaction('rally_replace'))
    const original = useReaction.mock.calls[0]
    expect(first.result.current.reactionRetryPending).toBe(true)
    first.unmount()
    useReaction.mockResolvedValue({ reaction_resolved: true, reaction_prompt: null })
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
    await act(async () => restored.result.current.handleReaction('decline'))
    expect(useReaction.mock.calls[1]).toEqual(original)
    expect(original.slice(0, 4)).toEqual(['session', 'rally_replace', 'fighter', 'hero'])
  })
  it.each([false, true])('resumes the saved AI turn only after all pushing choices finish (%s)', pending => {
    sessionStorage.clear()
    useReaction.mockReset().mockResolvedValue({ reaction_resolved: true, attack_roll_resumed: true,
      ai_turn_resumable: !pending, pending_save: pending, pending_movement: pending,
      reaction_prompt: pending ? { trigger: 'readied_attack', pending_reaction_id: 'next' } : null })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    return act(async () => {
      await hook.result.current.handleReaction('decline')
      expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: !pending })
    })
  })
  it('updates a pushed target after a third party defends without replacing the selected character resources', async () => {
    const next = { trigger: 'failed_saving_throw', reactor_character_id: 'pushed', pending_reaction_id: 'next-hazard' }
    useReaction.mockResolvedValue({ reaction_resolved: true, attack_roll_resumed: true,
      pending_pushing: true, pending_movement: true, pending_save: true, reaction_prompt: next,
      actor_state: { target_id: 'hero', hp_current: 17, class_resources: { indomitable_remaining: 1 } },
      target_results: [{ target_id: 'pushed', hp_current: 24, position: { x: 5, y: 8 },
        class_resources: { indomitable_remaining: 2 } }],
      entity_positions: { hero: { x: 8, y: 8 }, pushed: { x: 5, y: 8 } },
      turn_state: { reaction_used: true }, remaining_slots: { '1st': 2 } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('shield'))
    const update = deps.setCombat.mock.calls[0][0]
    const updated = update({ entities: { hero: { hp_current: 17 }, pushed: { hp_current: 28 } },
      entity_positions: { hero: { x: 8, y: 8 }, pushed: { x: 5, y: 7 } } })
    expect(updated.entities.pushed.hp_current).toBe(24)
    expect(updated.entity_positions.pushed).toEqual({ x: 5, y: 8 })
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 1 })
    expect(deps.setPlayerSpellSlots).toHaveBeenCalledWith({ '1st': 2 })
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('applies the final pushed position and keeps the original attack recovery under player control', async () => {
    useReaction.mockResolvedValue({ reaction_resolved: true, attack_roll_resumed: true,
      pending_save: false, pending_pushing: false, pending_movement: false, reaction_prompt: null,
      target_state: { target_id: 'hero', hp_current: 18, position: { x: 5, y: 9 } },
      actor_state: { target_id: 'hero', hp_current: 18, class_resources: { indomitable_remaining: 1 } },
      maneuver_effect: { name: 'pushing', distance_ft: 15 }, turn_state: { movement_used: 3, reaction_used: false } })
    const deps = props({ reactionPrompt: { trigger: 'failed_saving_throw', reactor_character_id: 'hero',
      pending_reaction_id: 'push-hazard' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('indomitable'))
    const update = deps.setCombat.mock.calls[0][0]
    const result = update({ entities: { hero: { hp_current: 20 } }, entity_positions: { hero: { x: 5, y: 7 } } })
    expect(result.entity_positions.hero).toEqual({ x: 5, y: 9 })
    expect(result.entities.hero.hp_current).toBe(18)
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 1 })
    expect(deps.setTurnState).toHaveBeenCalledWith({ movement_used: 3, reaction_used: false })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('keeps a reaction route waiting on the next hazard while showing only the current saver resources', async () => {
    const next = { trigger: 'failed_saving_throw', reactor_character_id: 'passenger', pending_reaction_id: 'hazard-2' }
    useReaction.mockResolvedValue({ pending_movement: true, pending_save: true, reaction_resolved: true,
      reaction_prompt: next, actor_state: { class_resources: { indomitable_remaining: 1 } },
      turn_state: { reaction_used: false },
      reaction_movement_result: { actor_id: 'carrier', cost_ft: 5,
        actor_state: { class_resources: { indomitable_remaining: 2 } } } })
    const deps = props({ reactionPrompt: { trigger: 'failed_saving_throw', reactor_character_id: 'hero',
      pending_reaction_id: 'hazard-1' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('indomitable'))
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 1 })
    expect(deps.setTurnState).toHaveBeenCalledWith({ reaction_used: false })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(hook.result.current.reactionRetryPending).toBe(false)
  })

  it('keeps a maneuver move suspended while another character must defend', async () => {
    const next = { trigger: 'incoming_attack', reactor_character_id: 'passenger', pending_reaction_id: 'passenger-hit' }
    useReaction.mockResolvedValue({ pending_movement: true, reaction_resolved: false, reaction_prompt: next,
      reaction_effect: { type: 'reaction_movement', distance_ft: 5, cost_ft: 5, budget_ft: 15 },
      turn_state: { reaction_used: true, movement_used: 25 } })
    const deps = props({ reactionPrompt: { trigger: 'maneuver_movement', reactor_character_id: 'hero',
      pending_reaction_id: 'maneuver', target_id: 'enemy' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('maneuver_move'))
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
  it('uses the passenger resources when a shield finishes someone else’s reaction move', async () => {
    useReaction.mockResolvedValue({ pending_movement: false, reaction_prompt: null, remaining_slots: { '1st': 2 },
      turn_state: { reaction_used: true }, actor_state: { class_resources: { passenger_resource: 1 } },
      reaction_movement_result: { actor_id: 'carrier', distance_ft: 10,
        actor_state: { class_resources: { carrier_resource: 2 } } } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('shield'))
    expect(deps.setPlayerSpellSlots).toHaveBeenCalledWith({ '1st': 2 })
    expect(deps.setClassResources).toHaveBeenCalledWith({ passenger_resource: 1 })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
  })
  it('uses the defender resources when Shield resumes another character’s paid spell', async () => {
    useReaction.mockResolvedValue({ action: 'spell', damage: 0, pending_save: false,
      reaction_resolved: true, reaction_prompt: null, remaining_slots: { '1st': 2 },
      turn_state: { reaction_used: true }, caster_turn_state: { action_used: true },
      actor_state: { class_resources: { sorcery_points: 1 } },
      caster_state: { class_resources: { sorcery_points: 1 } },
      reaction_effect: { hit_blocked: true, class_resources: { defender_resource: 2 } } })
    const deps = props({ reactionPrompt: { trigger: 'incoming_attack', resolution_stage: 'before_hit_confirmation',
      spell_hit_owner_id: 'caster', pending_reaction_id: 'spell-hit', reactor_character_id: 'hero',
      attacker_id: 'caster', combat_id: 'battle' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(() => hook.result.current.handleReaction('shield'))
    expect(useReaction).toHaveBeenCalledExactlyOnceWith('session', 'shield', 'caster', 'hero', {
      pendingReactionId: 'spell-hit', combatId: 'battle' })
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(deps.setClassResources).toHaveBeenCalledExactlyOnceWith({ defender_resource: 2 })
    expect(deps.setPlayerSpellSlots).toHaveBeenCalledExactlyOnceWith({ '1st': 2 })
    expect(deps.setTurnState).toHaveBeenCalledExactlyOnceWith({ reaction_used: true })
  })
  it.each([['commanders_strike', 'commanders_melee'], ['melee_attack_missed', 'riposte']])(
    'waits for a third-party guard after %s without showing attack dice', async (trigger, reaction) => {
    useReaction.mockResolvedValue({ reaction_resolved: true, pending_save: true, awaiting_attack: true,
      reaction_prompt: null, narration: '已接受指挥，等待护卫，尚未掷骰。',
      reaction_effect: { reaction_type: reaction, attack_rolled: false } })
    const deps = props({ reactionPrompt: { trigger, pending_reaction_id: 'commanded',
      reactor_character_id: 'hero', target_id: 'ward', combat_id: 'battle' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction(reaction, 'ward'))
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(hook.result.current.reactionRetryPending).toBe(false)
  })
  it.each(['commanders', 'riposte'])('shows the %s attack only once when Protection hands off to another player’s defense', async (parent) => {
    const dice = { faces: 20, result: 14, rolls: [18, 14], count: 2, label: '指挥官突击：攻击' }
    useReaction.mockResolvedValue({ reaction_resolved: true, pending_save: true, awaiting_attack: false,
      reaction_prompt: null, dice_roll: dice, reaction_effect: { reaction_type: 'protection' } })
    const deps = props({ reactionPrompt: { trigger: 'ally_attack_declared', pending_reaction_id: 'protect-command',
      parent_kind: parent, commanders_owner_id: 'commander', reactor_character_id: 'hero',
      attacker_id: 'ally', protected_id: 'ward', combat_id: 'battle' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('protection'))
    expect(useReaction).toHaveBeenCalledWith('session', 'protection', 'ally', 'hero', {
      pendingReactionId: 'protect-command', combatId: 'battle' })
    expect(deps.showDice).toHaveBeenCalledExactlyOnceWith({ ...dice, source: 'server' })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
  it('returns a protected attack to its original actor without scheduling AI', async () => {
    useReaction.mockResolvedValue({ attack_roll_resumed: true, pending_save: false, reaction_prompt: null,
      dice_roll: { faces: 20, rolls: [18, 16], result: 16, count: 2 } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('protection'))
    expect(deps.showDice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ rolls: [18, 16], source: 'server' }))
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
  beforeEach(() => {
    sessionStorage.clear()
    vi.resetAllMocks()
    useReaction.mockResolvedValue({ action: 'reaction', narration: 'Resolved',
      turn_state: { reaction_used: true }, remaining_slots: { '1st': 0 } })
  })

  it('binds the decision to the trigger and schedules from a fresh snapshot', async () => {
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => { await hook.result.current.handleReaction('shield') })
    expect(useReaction).toHaveBeenCalledWith('session', 'shield', 'enemy', 'hero', {
      pendingReactionId: 'event', combatId: 'battle',
    })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
  })

  it('sends and animates the chosen evasive reaction movement', async () => {
    useReaction.mockResolvedValue({ reaction_effect: {
      evasive_footwork: { faces: 10, rolls: [5], total: 5, ac_bonus: 5, ended: true },
    } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('maneuver_move', 'enemy', 'hero', {
      maneuver_move_path: [{ x: 4, y: 5 }], evasive_footwork: true,
    }))
    expect(useReaction).toHaveBeenCalledWith('session', 'maneuver_move', 'enemy', 'hero',
      expect.objectContaining({ evasiveFootwork: true, maneuverMovePath: [{ x: 4, y: 5 }] }))
    expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', faces: 10, result: 5 }))
  })

  it('keeps interrupted movement waiting and does not animate its paid evasive die twice', async () => {
    useReaction.mockResolvedValue({ pending_movement: true, pending_save: true,
      reaction_prompt: { pending_reaction_id: 'concentration-save' },
      movement_result: { movement: { evasive_footwork: { faces: 10, rolls: [4], total: 4 } } },
      dice_roll: { faces: 10, rolls: [3], result: 3, label: '招架优势骰' },
      actor_state: { target_id: 'hero', class_resources: { superiority_dice_remaining: 2 } } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('parry'))
    expect(deps.showDice).toHaveBeenCalledTimes(1)
    expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ rolls: [3], source: 'server' }))
    expect(deps.setReactionPrompt).toHaveBeenCalledWith({ pending_reaction_id: 'concentration-save' })
    expect(deps.setClassResources).toHaveBeenCalledWith({ superiority_dice_remaining: 2 })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('waits for another player’s child save even when its private prompt is absent', async () => {
    useReaction.mockResolvedValue({ pending_movement: true, pending_save: true, reaction_prompt: null,
      actor_state: { target_id: 'hero', class_resources: { superiority_dice_remaining: 3 } },
      turn_state: { reaction_used: true }, movement_result: { entity_id: 'hero', x: 6, y: 5 } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('parry'))
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
    expect(deps.setClassResources).toHaveBeenCalledWith({ superiority_dice_remaining: 3 })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(hook.result.current.reactionRetryPending).toBe(false)
  })

  it.each(['protection', 'parry', 'shield', 'indomitable', 'precision_attack', 'sweeping_attack', 'trip_attack', 'bardic_maneuver_save'])('restores the original %s choice after a lost response and remount', async type => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => { await first.result.current.handleReaction(type, type === 'sweeping_attack' ? 'secondary' : null) })
    const original = useReaction.mock.calls[0]
    if (type === 'sweeping_attack') expect(original[2]).toBe('secondary')
    expect(first.result.current.reactionRetryPending).toBe(true)
    first.unmount()
    const deps = props({ reactionPrompt: null })
    const restored = renderHook(() => useCombatReactionFlow(deps))
    expect(restored.result.current.reactionRecoveryPrompt.pending_reaction_id).toBe('event')
    await act(async () => { await restored.result.current.handleReaction('hellish_rebuke', 'different') })
    expect(useReaction.mock.calls[1]).toEqual(original)
    expect(restored.result.current.reactionNeedsRecovery).toBe(false)
  })
  it('does not advance AI after a defender resolves a weapon maneuver save', async () => {
    useReaction.mockResolvedValueOnce({ attack_save_resolved: true, pending_save: false, reaction_prompt: null,
      turn_state: { reaction_used: false }, target_state: { target_id: 'hero', class_resources: { indomitable_remaining: 0 } } })
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('indomitable'))
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 0 })
  })

  it('hands an attack maneuver back to the attack flow without advancing AI or consuming a reaction', async () => {
    const resolution = { attack_maneuver_resolved: true, hit: true,
      turn_state: { reaction_used: false }, class_resources: { superiority_dice_remaining: 2 } }
    useReaction.mockResolvedValueOnce(resolution)
    const deps = props({ onAttackManeuverResolved: vi.fn(), reactionPrompt: {
      trigger: 'weapon_attack_roll', pending_reaction_id: 'precision-1', reactor_character_id: 'hero', target_id: 'enemy' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => hook.result.current.handleReaction('precision_attack'))
    expect(deps.onAttackManeuverResolved).toHaveBeenCalledWith(resolution)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(deps.setTurnState).toHaveBeenCalledWith({ reaction_used: false })
    expect(deps.setClassResources).toHaveBeenCalledWith({ superiority_dice_remaining: 2 })
  })

  it('preserves an uncertain decline and does not advance on network failure', async () => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => { await hook.result.current.handleCancelReaction(deps.reactionPrompt) })
    expect(deps.setReactionPrompt).not.toHaveBeenCalledWith(null)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    await act(async () => { await hook.result.current.handleReaction('shield') })
    expect(useReaction.mock.calls[1][1]).toBe('decline')
    expect(useReaction.mock.calls[1]).toEqual(useReaction.mock.calls[0])
  })

  it.each(['shield', 'hellish_rebuke', 'absorb_elements'])('retains the chosen %s slot through a lost response and remount', async reactionType => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => { await first.result.current.handleReaction(reactionType, null, 'hero', { spell_slot_level: 4 }) })
    const original = useReaction.mock.calls[0]
    expect(original[4]).toMatchObject({ spellSlotLevel: 4, pendingReactionId: 'event', combatId: 'battle' })
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => { await restored.result.current.handleReaction(reactionType, null, 'hero', { spell_slot_level: 1 }) })
    expect(useReaction.mock.calls[1]).toEqual(original)
  })

  it.each([undefined, 'subtle'])('replays the exact Counterspell mode (%s) when the other same-slot option appears', async metamagic => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => first.result.current.handleReaction('counterspell', 'mage', 'hero',
      { spell_slot_level: 3, ...(metamagic ? { metamagic } : {}) }))
    const original = useReaction.mock.calls[0]
    expect(original).toEqual(['session', 'counterspell', 'mage', 'hero', { spellSlotLevel: 3,
      pendingReactionId: 'event', combatId: 'battle', ...(metamagic ? { metamagic } : {}) }])
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => restored.result.current.handleReaction('counterspell', 'mage', 'hero',
      { spell_slot_level: 3, ...(metamagic ? {} : { metamagic: 'subtle' }) }))
    expect(useReaction.mock.calls[1]).toEqual(original)
  })

  it.each(['shield', 'absorb_elements'])('recovers the original Subtle %s when ordinary at the same tier is selected after remount', async reactionType => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => first.result.current.handleReaction(reactionType, 'enemy', 'hero',
      { spell_slot_level: 4, metamagic: 'subtle' }))
    const original = ['session', reactionType, 'enemy', 'hero', { spellSlotLevel: 4, metamagic: 'subtle',
      pendingReactionId: 'event', combatId: 'battle' }]
    expect(useReaction.mock.calls).toEqual([original])
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => restored.result.current.handleReaction(reactionType, 'enemy', 'hero', { spell_slot_level: 4 }))
    expect(useReaction.mock.calls).toEqual([original, original])
  })

  it.each([
    ['ordinary racial', { rebuke_source: 'infernal_legacy' }, { rebukeSource: 'infernal_legacy' }],
    ['subtle racial', { rebuke_source: 'infernal_legacy', metamagic: 'subtle' }, { rebukeSource: 'infernal_legacy', metamagic: 'subtle' }],
    ['subtle spell slot', { metamagic: 'subtle' }, { metamagic: 'subtle' }],
  ])('retries the exact %s Rebuke source, mode, and attacker after remount', async (_label, chosen, expected) => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => first.result.current.handleReaction('hellish_rebuke', 'original-attacker', 'hero', {
      spell_slot_level: 2, ...chosen,
    }))
    const original = useReaction.mock.calls[0]
    expect(original).toEqual(['session', 'hellish_rebuke', 'original-attacker', 'hero', {
      pendingReactionId: 'event', combatId: 'battle', spellSlotLevel: 2, ...expected,
    }])
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => restored.result.current.handleReaction('hellish_rebuke', 'different', 'hero', {
      spell_slot_level: 2, ...(chosen.rebuke_source ? {} : { rebuke_source: 'infernal_legacy' }),
    }))
    expect(useReaction.mock.calls[1]).toEqual(original)
  })

  it.each(['none', 'precision', 'lunging'])('retains the %s launch choice after a lost response and remount', async attackManeuver => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => first.result.current.handleReaction('ready_attack', null, 'hero', { attack_maneuver: attackManeuver }))
    const original = useReaction.mock.calls[0]
    expect(original[4]).toMatchObject({ attackManeuver, pendingReactionId: 'event', combatId: 'battle' })
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => restored.result.current.handleReaction('ready_attack', null, 'hero', {
      attack_maneuver: attackManeuver === 'none' ? 'precision' : 'none',
    }))
    expect(useReaction.mock.calls[1]).toEqual(original)
  })

  it('retains the selected d20 through a lost response and remount', async () => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => { await first.result.current.handleReaction('indomitable', null, 'hero', { indomitable_die: 'other' }) })
    const original = useReaction.mock.calls[0]
    expect(original[4]).toMatchObject({ indomitableDie: 'other', pendingReactionId: 'event', combatId: 'battle' })
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => { await restored.result.current.handleReaction('indomitable', null, 'hero', { indomitable_die: 'used' }) })
    expect(useReaction.mock.calls[1]).toEqual(original)
  })
  it('retains the chosen held object after a lost response and remount', async () => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => first.result.current.handleReaction('disarm_attack', 'enemy', 'hero', { maneuver_item_key: 'weapon:1:original' }))
    const original = useReaction.mock.calls[0]
    expect(original[4]).toMatchObject({ maneuverItemKey: 'weapon:1:original', pendingReactionId: 'event', combatId: 'battle' })
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => restored.result.current.handleReaction('disarm_attack', 'enemy', 'hero', { maneuver_item_key: 'weapon:0:changed' }))
    expect(useReaction.mock.calls[1]).toEqual(original)
  })
  it.each([0, 15])('retains the chosen push distance %i through a lost response and remount', async distance => {
    useReaction.mockRejectedValueOnce(new Error('network'))
    const first = renderHook(() => useCombatReactionFlow(props()))
    await act(async () => first.result.current.handleReaction('pushing_attack', 'enemy', 'hero', { maneuver_distance_ft: distance }))
    const original = useReaction.mock.calls[0]
    expect(original[4]).toMatchObject({ maneuverDistanceFt: distance, pendingReactionId: 'event', combatId: 'battle' })
    first.unmount()
    const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
    await act(async () => restored.result.current.handleReaction('pushing_attack', 'enemy', 'hero', { maneuver_distance_ft: 5 }))
    expect(useReaction.mock.calls[1]).toEqual(original)
  })

  it('deduplicates clicks and displays the actual server dice', async () => {
    let resolve
    useReaction.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    let first
    act(() => { first = hook.result.current.handleReaction('hellish_rebuke') })
    await act(async () => { await hook.result.current.handleReaction('shield') })
    expect(useReaction).toHaveBeenCalledTimes(1)
    const dice = { faces: 10, result: 11, rolls: [5, 6], count: 2, label: 'Hellish Rebuke' }
    await act(async () => { resolve({ dice_roll: dice }); await first })
    expect(deps.showDice).toHaveBeenCalledWith({ ...dice, source: 'server' })
  })

  it.each([400, 409])('allows a new choice after a definite resource/component rejection (%s)', async status => {
    useReaction.mockRejectedValueOnce(Object.assign(new Error('slot or component unavailable'), { status }))
    const deps = props()
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => { await hook.result.current.handleReaction('shield') })
    expect(hook.result.current.reactionRetryPending).toBe(false)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    await act(async () => { await hook.result.current.handleCancelReaction(deps.reactionPrompt) })
    expect(useReaction.mock.calls[1][1]).toBe('decline')
  })

  it.each([null, 'host-account'])('ignores a reaction journal without an account owner (%s)', userId => {
    sessionStorage.setItem('combat-reaction:session:battle', JSON.stringify({
      type: 'shield', targetId: 'enemy', characterId: 'hero',
      options: { pendingReactionId: 'legacy', combatId: 'battle' },
      prompt: { pending_reaction_id: 'legacy', reactor_character_id: 'hero' },
    }))
    const { result } = renderHook(() => useCombatReactionFlow(props({ userId, reactionPrompt: null })))
    expect(result.current.reactionRetryPending).toBe(false)
    expect(result.current.reactionRecoveryPrompt).toBeUndefined()
    expect(useReaction).not.toHaveBeenCalled()
  })

  it('does not apply an in-flight reaction from the prior account to the same character', async () => {
    let resolve
    useReaction.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const deps = props({ userId: 'first-account', onSpellResolved: vi.fn() })
    const rendered = renderHook(value => useCombatReactionFlow(value), { initialProps: deps })
    let request
    act(() => { request = rendered.result.current.handleReaction('shield') })
    rendered.rerender({ ...deps, userId: 'next-account' })
    await act(async () => {
      resolve({ remaining_slots: { '1st': 0 }, reaction_prompt: deps.reactionPrompt })
      await request
    })
    expect(deps.onSpellResolved).not.toHaveBeenCalled()
    expect(deps.setReactionPrompt).not.toHaveBeenCalled()
    expect(deps.setPlayerSpellSlots).not.toHaveBeenCalled()
    expect(deps.loadCombatSnapshot).not.toHaveBeenCalled()
    expect(rendered.result.current.reactionRetryPending).toBe(false)
  })

  it('does not apply a late response to another actor', async () => {
    let resolve
    useReaction.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const deps = props()
    const hook = renderHook(value => useCombatReactionFlow(value), { initialProps: deps })
    let first
    act(() => { first = hook.result.current.handleReaction('shield') })
    hook.rerender({ ...deps, playerId: 'other', reactionPrompt: null })
    await act(async () => { resolve({ remaining_slots: { '1st': 0 } }); await first })
    expect(deps.setPlayerSpellSlots).not.toHaveBeenCalled()
    expect(deps.loadCombatSnapshot).not.toHaveBeenCalled()
    expect(hook.result.current.reactionRetryPending).toBe(false)
  })


  it.each([
    ['shield', 'rendered snapshot'],
    ['counterspell', 'accepted WebSocket revision'],
  ])('keeps the newer same-character window when the %s receipt arrives after the %s', async (type, source) => {
    let resolve
    useReaction.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const prior = { trigger: type === 'shield' ? 'incoming_attack' : 'spell_cast',
      pending_reaction_id: 'original-defence', reactor_character_id: 'hero', combat_id: 'battle' }
    const next = { trigger: 'spell_cast', pending_reaction_id: 'current-counter',
      reactor_character_id: 'hero', combat_id: 'battle' }
    const acceptedRevision = vi.fn().mockReturnValue(10)
    const deps = props({ combat: { combat_id: 'battle', combat_revision: 10 }, reactionPrompt: prior,
      onSpellResolved: vi.fn(), onAttackManeuverResolved: vi.fn(), currentRevision: acceptedRevision })
    const hook = renderHook(value => useCombatReactionFlow(value), { initialProps: deps })
    let request
    act(() => { request = hook.result.current.handleReaction(type, 'enemy', 'hero', { spell_slot_level: 3 }) })
    if (source === 'rendered snapshot') {
      hook.rerender({ ...deps, combat: { ...deps.combat, combat_revision: 12 }, reactionPrompt: next })
    } else {
      // The session can accept a socket event before React commits its next render.
      acceptedRevision.mockReturnValue(12)
    }
    await act(async () => {
      resolve({ combat_revision: 11, reaction_prompt: null, remaining_slots: { '3rd': 1 },
        turn_state: { reaction_used: true }, attack_maneuver_resolved: true,
        dice_roll: { faces: 20, result: 11, rolls: [11] } })
      await request
    })
    expect(useReaction).toHaveBeenCalledOnce()
    expect(useReaction).toHaveBeenCalledWith('session', type, 'enemy', 'hero', {
      combatId: 'battle', pendingReactionId: 'original-defence', spellSlotLevel: 3 })
    expect(deps.setReactionPrompt).not.toHaveBeenCalled()
    expect(deps.setPlayerSpellSlots).not.toHaveBeenCalled()
    expect(deps.setTurnState).not.toHaveBeenCalled()
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(deps.onSpellResolved).toHaveBeenCalledWith(expect.objectContaining({ combat_revision: 11 }))
    expect(deps.onAttackManeuverResolved).not.toHaveBeenCalled()
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(hook.result.current.reactionRetryPending).toBe(false)
  })

  it('does not submit an unbound reaction', async () => {
    const deps = props({ reactionPrompt: null })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => { await hook.result.current.handleReaction('shield') })
    expect(useReaction).not.toHaveBeenCalled()
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: false, scheduleAi: false })
  })

  it('keeps the next failed-save choice visible and never schedules AI during it', async () => {
    const next = { trigger: 'failed_saving_throw', pending_reaction_id: 'next-save', reactor_character_id: 'hero' }
    useReaction.mockResolvedValue({ pending_save: true, reaction_prompt: next,
      class_resources: { indomitable_remaining: 1 } })
    const deps = props({ reactionPrompt: { trigger: 'failed_saving_throw', pending_reaction_id: 'first-save', reactor_character_id: 'hero' } })
    deps.loadCombatSnapshot.mockRejectedValue(new Error('snapshot offline'))
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => { await hook.result.current.handleReaction('indomitable') })
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(next)
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 1 })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(deps.setError).toHaveBeenCalledWith(expect.stringContaining('snapshot offline'))
  })

  it('keeps another caster’s slots and resources separate when a spell-save choice finishes', async () => {
    useReaction.mockResolvedValue({ action: 'spell', pending_save: false,
      actor_state: { entity_id: 'caster', class_resources: { sorcery_points: 2 }, spell_slots: { '3rd': 1 } },
      caster_turn_state: { action_used: true },
      reaction_effect: { class_resources: { indomitable_remaining: 0 } },
      dice_roll: { faces: 20, result: 19, rolls: [19], count: 1, label: '不屈：法术豁免' } })
    const deps = props({ reactionPrompt: { trigger: 'failed_saving_throw', pending_reaction_id: 'save', reactor_character_id: 'hero' } })
    const hook = renderHook(() => useCombatReactionFlow(deps))
    await act(async () => { await hook.result.current.handleReaction('indomitable') })
    expect(deps.setPlayerSpellSlots).not.toHaveBeenCalled()
    expect(deps.setTurnState).not.toHaveBeenCalled()
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 0 })
    expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', result: 19 }))
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
  })
})


it('recovers the exact movement route and stand-up choice after reload', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new Error('network')).mockResolvedValue({ reaction_resolved: true })
  const first = renderHook(() => useCombatReactionFlow(props()))
  await act(async () => first.result.current.handleReaction('maneuver_move', 'enemy', 'hero', {
    maneuver_move_path: [{ x: 4, y: 5 }, { x: 3, y: 5 }], maneuver_stand_up: false,
  }))
  const original = useReaction.mock.calls[0]
  expect(original[4]).toMatchObject({ maneuverMovePath: [{ x: 4, y: 5 }, { x: 3, y: 5 }], maneuverStandUp: false })
  first.unmount()
  const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null })))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
})

it('retries the same Ready hit maneuver after reload and waits for a private target save', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new Error('network')).mockResolvedValue({
    reaction_resolved: true, pending_movement: true, pending_save: true, reaction_prompt: null,
  })
  const deps = props({ reactionPrompt: { trigger: 'weapon_attack_roll', resolution_stage: 'before_attack_effect',
    maneuver_stage: 'hit', attack_source: 'ready', pending_reaction_id: 'ready-hit',
    reactor_character_id: 'hero', target_id: 'ally', movement_owner_id: 'carrier', combat_id: 'battle' } })
  const first = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => first.result.current.handleReaction('trip_attack', 'ally', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  const restoredDeps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(restoredDeps))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(restoredDeps.setReactionPrompt).toHaveBeenCalledWith(null)
  expect(restoredDeps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it('recovers the original subset of weapon dice after a lost response and remount', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({
    reaction_resolved: true, attack_roll_resumed: true, weapon_dice_choice: { rolls: [1, 6] } })
  const deps = props({ reactionPrompt: { trigger: 'weapon_damage_dice', pending_reaction_id: 'dice-1',
    reactor_character_id: 'hero', target_id: 'enemy', combat_id: 'battle' } })
  const first = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => first.result.current.handleReaction('gwf_reroll', 'enemy', 'hero', { gwf_dice: [1, 3] }))
  const original = useReaction.mock.calls[0]
  expect(original.at(-1)).toEqual(expect.objectContaining({ gwfDice: [1, 3] }))
  first.unmount()
  const onAttackManeuverResolved = vi.fn()
  const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: null, onAttackManeuverResolved })))
  await act(async () => restored.result.current.handleReaction('decline'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(restored.result.current.reactionRetryPending).toBe(false)
  expect(onAttackManeuverResolved).toHaveBeenCalledOnce()
})

it('waits for another player’s defense after Protection even when that prompt is private', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockResolvedValue({ reaction_resolved: true, pending_save: true,
    reaction_prompt: null, legendary_action: { resolution: 'attack', awaiting_reaction: true } })
  const deps = props({ reactionPrompt: { trigger: 'ally_attack_declared',
    resolution_stage: 'before_attack', pending_reaction_id: 'protect', reactor_character_id: 'hero',
    attacker_id: 'boss', target_id: 'boss', protected_id: 'ally', combat_id: 'battle' } })
  const hook = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => hook.result.current.handleReaction('protection'))
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  expect(hook.result.current.reactionRetryPending).toBe(false)
})

it('returns active hit confirmation to its attacker without advancing AI or inventing damage', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockResolvedValue({ reaction_resolved: true, attack_roll_resumed: true,
    reaction_prompt: null, remaining_slots: { '1st': 2 }, reaction_effect: { hit_blocked: false } })
  const deps = props({ reactionPrompt: { trigger: 'incoming_attack', resolution_stage: 'before_hit_confirmation',
    pending_reaction_id: 'active-hit', reactor_character_id: 'hero', target_id: 'ally', combat_id: 'battle' } })
  const hook = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => hook.result.current.handleReaction('shield'))
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.setPlayerSpellSlots).toHaveBeenCalledWith({ '1st': 2 })
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
})

it('shows only the resumed attack die while another player must finish an interrupted move', async () => {
  sessionStorage.clear()
  const dice = { faces: 20, result: 12, rolls: [12, 18], count: 2, label: '移动触发的攻击' }
  useReaction.mockReset().mockResolvedValue({ reaction_resolved: true, pending_movement: true,
    reaction_prompt: null, dice_roll: dice,
    movement_result: { entity_id: 'ally', x: 6, y: 5, movement_used: 1,
      movement: { evasive_footwork: { faces: 10, rolls: [4], total: 4 } } } })
  const deps = props({ reactionPrompt: { trigger: 'ally_attack_declared', resolution_stage: 'before_attack',
    pending_reaction_id: 'protect-move', reactor_character_id: 'hero', target_id: 'enemy',
    movement_owner_id: 'ally', combat_id: 'battle' } })
  const hook = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => hook.result.current.handleReaction('protection'))
  expect(deps.showDice).toHaveBeenCalledTimes(1)
  expect(deps.showDice).toHaveBeenCalledWith({ ...dice, source: 'server' })
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
})


it.each(['legendary', 'lair'])('restores a %s arrival choice and waits for a private Ready decision', async kind => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'failed_saving_throw', pending_reaction_id: 'boss-arrival',
    reactor_character_id: 'hero', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('decline', 'hero', 'hero'))
  const original = useReaction.mock.calls[0]
  first.unmount()
  useReaction.mockResolvedValue({ reaction_resolved: true, pending_save: false, pending_movement: false,
    awaiting_attack: true, awaiting_reaction: true, reaction_prompt: null, return_boss: kind,
    [kind + '_action']: { total_damage: 3, awaiting_reaction: true } })
  const deps = props({ reactionPrompt: null })
  const restored = renderHook(() => useCombatReactionFlow(deps))
  await act(async () => restored.result.current.handleReaction('indomitable'))
  expect(useReaction.mock.calls[1]).toEqual(original)
  expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
  expect(deps.showDice).not.toHaveBeenCalled()
  expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it('retries the original Magic Initiate Shield after remounting with a live slot option', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
  const prompt = { trigger: 'incoming_attack', reactor_character_id: 'hero', attacker_id: 'enemy',
    pending_reaction_id: 'shield-feat', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('shield', 'enemy', 'hero', {
    shield_source: 'magic_initiate',
  }))
  expect(useReaction).toHaveBeenCalledWith('session', 'shield', 'enemy', 'hero', {
    shieldSource: 'magic_initiate', pendingReactionId: 'shield-feat', combatId: 'battle',
  })
  first.unmount()
  useReaction.mockResolvedValue({ reaction_resolved: true })
  const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  expect(restored.result.current.reactionRetryPending).toBe(true)
  await act(async () => restored.result.current.handleReaction('shield', 'enemy', 'hero', { spell_slot_level: 1 }))
  expect(useReaction.mock.calls[1]).toEqual(useReaction.mock.calls[0])
  expect(restored.result.current.reactionRetryPending).toBe(false)
})

it('retries the original combat Magic Initiate Absorb Elements source, element and mode after remounting', async () => {
  sessionStorage.clear()
  useReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({ reaction_resolved: true })
  const prompt = { trigger: 'hazard_absorb', reactor_character_id: 'hero', target_id: 'fire',
    pending_reaction_id: 'paid-absorb', combat_id: 'battle' }
  const first = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  await act(async () => first.result.current.handleReaction('absorb_elements', 'fire', 'hero', {
    absorb_elements_source: 'magic_initiate', spell_slot_level: 1, metamagic: 'subtle', absorb_elements_damage_type: 'acid',
  }))
  first.unmount()
  const restored = renderHook(() => useCombatReactionFlow(props({ reactionPrompt: prompt })))
  expect(restored.result.current.reactionRetryPending).toBe(true)
  await act(async () => restored.result.current.handleReaction('absorb_elements', 'another-source', 'another-hero', { spell_slot_level: 1 }))
  const original = ['session', 'absorb_elements', 'fire', 'hero', {
    pendingReactionId: 'paid-absorb', combatId: 'battle', absorbElementsSource: 'magic_initiate',
    metamagic: 'subtle', absorbElementsDamageType: 'acid',
  }]
  expect(useReaction.mock.calls).toEqual([original, original])
  expect(restored.result.current.reactionRetryPending).toBe(false)
})
