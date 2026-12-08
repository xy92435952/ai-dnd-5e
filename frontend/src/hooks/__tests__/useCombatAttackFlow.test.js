import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
const { attackRoll, damageRoll, rollDice3D, playAudio } = vi.hoisted(() => ({
  attackRoll: vi.fn(), damageRoll: vi.fn(), rollDice3D: vi.fn(), playAudio: vi.fn(),
}))
vi.mock('../../api/client', () => ({ gameApi: { attackRoll, damageRoll } }))
vi.mock('../../utils/diceRoller', () => ({ rollDice3D }))
vi.mock('../../audio/gameAudio', () => ({ gameAudio: { play: playAudio } }))
import { useCombatAttackFlow } from '../useCombatAttackFlow'

const hit = { hit: true, d20: 15, attack_total: 20, target_ac: 12,
  pending_attack_id: 'hit-1', attacker_name: 'Hero', target_name: 'Goblin',
  damage_dice: '2d6+3', turn_state: { action_used: true }, class_resources: {},
}
const damage = { damage_dice: '2d6+3', damage_rolls: [2, 5], critical_damage_rolls: [],
  damage_total: 10, total_damage: 10, target_id: 'enemy-1', narration: 'Hit!',
  turn_state: { action_used: true }, combat_revision: 2,
}
function setup(overrides = {}) {
  const deps = { sessionId: 'session', playerId: 'hero', selectedTarget: 'enemy-1',
    isRanged: false, selectedWeaponName: 'Greatsword', combat: { combat_id: 'battle',
      round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'hero' }] },
    isProcessing: false, canActThisTurn: true, isPlayerTurn: () => true,
    processingRef: { current: false }, setIsProcessing: vi.fn(), setError: vi.fn(),
    showDice: vi.fn(), addLog: vi.fn(), setTurnState: vi.fn(), setCombat: vi.fn(),
    setSelectedTarget: vi.fn(), setSmitePrompt: vi.fn(), setCombatOver: vi.fn(),
    loadCombatSnapshot: vi.fn().mockResolvedValue({}), setClassResources: vi.fn(),
    setUseLuckyAttack: vi.fn(), setUseBardicAttack: vi.fn(), ...overrides }
  return { deps, ...renderHook(props => useCombatAttackFlow(props), { initialProps: deps }) }
}
async function run(result) { await act(async () => result.current.handleAttack()) }

it('restores a weapon dice choice as a wait without submitting damage again', async () => {
  sessionStorage.clear()
  attackRoll.mockReset()
  damageRoll.mockReset()
  const pending = { ...hit, pending_save: true, pending_damage: true, pending_weapon_dice: true }
  const { deps, result } = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
  await run(result)
  expect(damageRoll).not.toHaveBeenCalled()
  expect(deps.setError).toHaveBeenCalledWith('武器伤害骰已保存，请先完成巨武器战斗的逐骰选择。')
  expect(result.current.attackWaitingForSave).toBe(true)
})

describe('authoritative combat attacks', () => {
  it.each([false, true])('sends the non-lethal intent only for melee (ranged: %s)', async isRanged => {
    const { result } = setup({ nonLethal: true, isRanged })
    await run(result)
    const intent = attackRoll.mock.lastCall[1]
    if (isRanged) {
      expect(intent).not.toHaveProperty('non_lethal')
      expect(damageRoll.mock.lastCall).toEqual(['session', 'hit-1'])
    } else {
      expect(intent.non_lethal).toBe(true)
      expect(damageRoll.mock.lastCall).toEqual(['session', 'hit-1', { non_lethal: true }])
    }
  })

  it.each([false, true])('keeps paid damage recoverable for a return, including another controller (%s)', async privatePrompt => {
    const prompt = privatePrompt ? null : { reactor_character_id: 'ward', trigger: 'failed_saving_throw', pending_reaction_id: 'return-child' }
    damageRoll.mockResolvedValueOnce({ ...damage, return_attack: true, reaction_prompt: prompt,
      banishment_return: { pending_reaction_id: 'return-child' } })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      rule_result: '实际伤害 10；原攻击已结算，等待返场危险或准备动作',
    }))
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    const next = setup()
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll.mock.calls[1]).toEqual(['session', 'hit-1'])
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })
  it.each(['failed_saving_throw', 'incoming_attack', 'ally_attack_declared'])('keeps settled pushing damage recoverable for %s', async trigger => {
    const prompt = { reactor_character_id: 'ward', trigger, pending_reaction_id: 'push-child' }
    damageRoll.mockResolvedValueOnce({ ...damage, pending_pushing: true, pending_movement: true,
      pending_save: true, reaction_prompt: prompt })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      rule_result: '实际伤害 10；原攻击已结算，等待推离途中的豁免或反应',
    }))
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    const next = setup()
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll.mock.calls[1]).toEqual(['session', 'hit-1'])
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })

  it('waits for a snapshot-recovered push without submitting weapon damage again', async () => {
    const pending = { ...hit, pending_save: true, pending_pushing: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(attackRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('等待推离途中的豁免'))
    expect(hook.deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('keeps a missed attack recoverable until Riposte finishes without rolling its damage', async () => {
    const prompt = { reactor_character_id: 'ward', trigger: 'melee_attack_missed' }
    attackRoll.mockResolvedValueOnce({ ...hit, hit: false, pending_save: true, pending_riposte: true, reaction_prompt: prompt })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    attackRoll.mockResolvedValueOnce({ ...hit, hit: false, pending_save: false, pending_riposte: false })
    const next = setup()
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })
  it('recovers a missed attack from the server on another device and waits for Riposte', async () => {
    const pending = { ...hit, hit: false, pending_save: true, pending_riposte: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: {
      pending_attack: pending, pending_attack_intent: { request_id: 'saved-miss' },
    } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('原攻击未命中'))
  })
  it('keeps the paid attack recoverable while its source chooses retaliation defense', async () => {
    const prompt = { reactor_character_id: 'hero', resolution_stage: 'before_damage' }
    damageRoll.mockResolvedValueOnce({ ...damage, pending_retaliation: true, pending_save: true, reaction_prompt: prompt })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '实际伤害 10；原攻击已结算，等待反伤减免' }))
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    const next = setup()
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll.mock.calls[1]).toEqual(['session', 'hit-1'])
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })
  it('waits for a saved retaliation choice without resubmitting weapon damage', async () => {
    const pending = { ...hit, pending_save: true, pending_retaliation: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('等待反伤减免'))
  })
  it('shows paid damage while waiting for concentration and preserves its recovery command', async () => {
    const prompt = { reactor_character_id: 'ward', trigger: 'failed_saving_throw' }
    damageRoll.mockResolvedValueOnce({ ...damage, pending_concentration: true, pending_save: true, reaction_prompt: prompt })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '实际伤害 10；等待专注豁免，已扣除HP' }))
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    const next = setup()
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll.mock.calls[1]).toEqual(['session', 'hit-1'])
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })
  it('does not roll damage again when the snapshot awaits concentration', async () => {
    const pending = { ...hit, pending_save: true, pending_concentration: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('伤害已经结算'))
  })
  it('keeps the paid attack recoverable through after-damage reactions', async () => {
    const prompt = { reactor_character_id: 'ward', resolution_stage: 'after_damage' }
    damageRoll.mockResolvedValueOnce({ ...damage, pending_after_damage: true, pending_save: true, reaction_prompt: prompt })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '实际伤害 10；原攻击已结算，等待伤后反应' }))
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    const next = setup()
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll.mock.calls[1]).toEqual(['session', 'hit-1'])
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })
  it('recovers an after-damage wait from a snapshot without rolling again', async () => {
    const pending = { ...hit, pending_save: true, pending_after_damage: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(attackRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('等待伤后反应'))
  })
  it.each(['pending_concentration', 'pending_retaliation', 'pending_after_damage', 'pending_pushing'])('does not show a late %s prompt on another selected actor', async flag => {
    let finish
    damageRoll.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const hook = setup({ setReactionPrompt: vi.fn() })
    let request
    await act(async () => { request = hook.result.current.handleAttack(); await Promise.resolve() })
    expect(damageRoll).toHaveBeenCalledTimes(1)
    hook.rerender({ ...hook.deps, playerId: 'other' })
    await act(async () => { finish({ ...damage, [flag]: true, reaction_prompt: { id: 'old' } }); await request })
    expect(hook.deps.setReactionPrompt).not.toHaveBeenCalled()
    expect(hook.deps.processingRef.current).toBe(false)
  })
  it('persists rolled damage while another player defends and resumes the original receipt', async () => {
    damageRoll.mockResolvedValueOnce({ pending_damage: true, pending_save: true, reaction_prompt: null,
      raw_damage: 10, damage_rolls: [2, 5], damage_dice: '2d6+3', narration: '伤害已掷出，等待减免。' })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    const intent = attackRoll.mock.calls[0][1]
    expect(first.deps.showDice).toHaveBeenCalledTimes(2)
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '等待伤害减免，尚未扣除HP' }))
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    expect(first.deps.setSelectedTarget).not.toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled()
    first.unmount()
    const resumed = setup()
    await run(resumed.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll.mock.calls).toEqual([['session', 'hit-1'], ['session', 'hit-1']])
    expect(resumed.result.current.attackNeedsRecovery).toBe(false)
    expect(resumed.deps.showDice).not.toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled() // Restored receipts do not replay audio.
  })
  it.each([4, 2])('shows the actual weapon reroll of %s without replaying the original attack die', async rerolled => {
    damageRoll.mockResolvedValueOnce({ ...damage, pending_damage: true, pending_save: true, pending_weapon_dice: true })
      .mockResolvedValueOnce({ ...damage, damage_rolls: [rerolled, 5],
        damage_roll: { gwf_choices: [{ index: 0, original: 2, result: rerolled }] } })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    expect(first.deps.showDice.mock.calls.map(([dice]) => dice.faces)).toEqual([20, 6])
    first.unmount()
    const resumed = setup()
    await run(resumed.result)
    expect(resumed.deps.showDice.mock.calls).toEqual([[expect.objectContaining({ faces: 6, rolls: [rerolled, 5] })]])
    expect(damageRoll.mock.calls).toEqual([['session', 'hit-1'], ['session', 'hit-1']])
  })
  it('keeps a saved Counterspell wait across a missing or older GET until a current snapshot closes it', async () => {
    const base = setup()
    const old = { ...base.deps.combat, combat_revision: 3 }
    base.deps.loadCombatSnapshot.mockRejectedValueOnce(new Error('lost GET'))
    damageRoll.mockResolvedValueOnce({ ...damage, combat_revision: 4, pending_damage: true, pending_save: true,
      pending_counterspell: true, reaction_prompt: null, narration: '已保存原伤害骰，等待反制。' })
    base.rerender({ ...base.deps, combat: old })
    await run(base.result)
    expect(base.result.current.attackWaitingForSave).toBe(true)

    base.rerender({ ...base.deps, combat: { ...old, turn_states: { hero: { pending_attack: hit } } } })
    expect(base.result.current.attackWaitingForSave).toBe(true)
    await run(base.result)
    expect(base.deps.setError).toHaveBeenLastCalledWith(expect.stringContaining('等待反制法术结算'))
    expect(damageRoll).toHaveBeenCalledTimes(1)

    base.rerender({ ...base.deps, combat: { ...old, combat_revision: 5 } })
    expect(base.result.current.attackWaitingForSave).toBe(false)
    expect(base.result.current.attackNeedsRecovery).toBe(true)
    await run(base.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(attackRoll.mock.calls[0][1])
    expect(damageRoll.mock.calls).toEqual([['session', 'hit-1'], ['session', 'hit-1']])
    expect(base.result.current.attackNeedsRecovery).toBe(false)
  })
  it('blocks duplicate damage from a recovered waiting snapshot', async () => {
    const pending = { ...hit, pending_damage: true, pending_save: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('等待目标选择伤害减免'))
    expect(hook.deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
  it('waits for hit defense without damage, then reloads the cancelled hit receipt', async () => {
    attackRoll.mockResolvedValueOnce({ ...hit, pending_defense: true, pending_save: true,
      reaction_prompt: null, narration: '等待目标选择护盾术。' })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    const intent = attackRoll.mock.calls[0][1]
    expect(damageRoll).not.toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled()
    expect(first.deps.showDice).toHaveBeenCalledTimes(1)
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '等待目标防御选择' }))
    first.unmount()
    attackRoll.mockResolvedValueOnce({ ...hit, hit: false, pending_save: false, pending_defense: false,
      narration: '护盾术挡下攻击。' })
    const recovered = setup()
    await run(recovered.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(recovered.result.current.attackNeedsRecovery).toBe(false)
  })
  it('restores the wait from the server and resumes the same damage after defense', async () => {
    const pending = { ...hit, pending_defense: true, pending_save: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('选择护盾术'))
    hook.rerender({ ...hook.deps, combat: { combat_id: 'battle',
      turn_states: { hero: { pending_attack: hit } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(false)
    await run(hook.result)
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
  })
  it('restores the paid Shield counterspell wait without submitting a damage roll', async () => {
    const pending = { ...hit, pending_defense: true, pending_save: true, pending_counterspell: true }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    await run(hook.result)
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('等待护盾术的反制结算'))
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
  })
  it('clears a cancelled damage step without announcing a hit or rolling damage', async () => {
    damageRoll.mockResolvedValue({ resolution: 'interrupted', total_damage: 0, damage_rolls: [],
      narration: '原目标已不存在，未掷伤害骰。', dice_result: { damage_rolled: false } })
    const hook = setup()
    await run(hook.result)
    expect(hook.deps.showDice).toHaveBeenCalledTimes(1) // The already-committed attack die only.
    expect(playAudio).not.toHaveBeenCalled()
    expect(hook.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '攻击已取消' }))
    expect(hook.result.current.attackNeedsRecovery).toBe(false)
    expect(hook.deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
  it('keeps the server damage-type breakdown in the live log without recomputing resistance', async () => {
    const components = [{ damage_type: 'slashing', damage_before_resistance: 6, damage_after_resistance: 3,
      resistance_applied: true }]
    damageRoll.mockResolvedValue({ ...damage, raw_damage: 6, total_damage: 3, damage_resolution_components: components })
    const hook = setup()
    await run(hook.result)
    expect(hook.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '实际伤害 3',
      dice_result: expect.objectContaining({ total_damage: 3, damage_resolution_components: components }) }))
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
  })
  it('waits for Protection without fabricated dice or a miss and retries the original attack', async () => {
    attackRoll.mockResolvedValueOnce({ awaiting_attack: true, pending_save: true, hit: false,
      reaction_prompt: null, narration: '等待另一位玩家护卫，尚未掷骰。', dice_result: { attack: {} } })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    const intent = attackRoll.mock.calls[0][1]
    expect(first.deps.showDice).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled()
    expect(first.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '等待护卫选择' }))
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    first.unmount()
    const restored = setup()
    await run(restored.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
  })
  it('recovers the saved pre-roll declaration from another device without inventing a new request', async () => {
    const intent = { request_id: 'server-request', entity_id: 'hero', target_id: 'enemy-1',
      combat_id: 'battle', action_type: 'melee', expected_turn_token: '1:0:hero' }
    const hook = setup({ selectedTarget: null, combat: { combat_id: 'battle',
      turn_states: { hero: { pending_attack_intent: intent } } } })
    await run(hook.result)
    expect(attackRoll).toHaveBeenCalledExactlyOnceWith('session', intent)
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
  })
  it('clears a cancelled declaration without showing a die or spending damage', async () => {
    attackRoll.mockResolvedValueOnce({ resolution: 'interrupted', hit: false,
      narration: '原攻击已无法发动；尚未掷骰。' })
    const hook = setup()
    await run(hook.result)
    expect(hook.deps.showDice).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.result.current.attackNeedsRecovery).toBe(false)
  })
  it('does not fabricate a damage die for a flat unarmed critical hit', async () => {
    attackRoll.mockResolvedValue({ ...hit, damage_dice: '4', is_crit: true })
    damageRoll.mockResolvedValue({ ...damage, damage_dice: '4', damage_rolls: [], critical_damage_rolls: [],
      is_crit: true, total_damage: 4, damage_total: 4 })
    const hook = setup({ selectedWeaponName: '' })
    await run(hook.result)
    expect(hook.deps.showDice.mock.calls.every(([arg]) => arg.faces === 20)).toBe(true)
    expect(hook.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ rule_result: '实际伤害 4' }))
  })
  beforeEach(() => {
    vi.resetAllMocks()
    sessionStorage.clear()
    attackRoll.mockResolvedValue(hit)
    damageRoll.mockResolvedValue(damage)
  })
  it('waits for the defender save without damage, then resumes the original hit from a fresh snapshot', async () => {
    const pending = { ...hit, maneuver: { name: 'trip', save_pending: true } }
    const hook = setup({ combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: pending } } } })
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    await run(hook.result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(hook.deps.setError).toHaveBeenCalledWith(expect.stringContaining('等待目标'))
    expect(hook.deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    hook.rerender({ ...hook.deps, combat: { combat_id: 'battle', turn_states: { hero: {
      pending_attack: { ...pending, maneuver: { name: 'trip', save_pending: false } },
    } } } })
    await run(hook.result)
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
    expect(attackRoll).not.toHaveBeenCalled()
  })
  it.each([false, true])('pauses an attack with hit=%s for a maneuver and resumes only its saved hit', async initiallyHit => {
    const prompt = { trigger: 'weapon_attack_roll', pending_reaction_id: 'precision-1', reactor_character_id: 'hero' }
    attackRoll.mockResolvedValueOnce({ ...hit, hit: initiallyHit, pending_maneuver: true, reaction_prompt: prompt })
    const first = setup({ setReactionPrompt: vi.fn() })
    await run(first.result)
    const intent = attackRoll.mock.calls[0][1]
    expect(first.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled()
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    first.unmount()
    const restored = setup()
    await run(restored.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
    expect(restored.result.current.attackNeedsRecovery).toBe(false)
  })
  it('clears the old attack after Precision is declined on another device', async () => {
    attackRoll.mockResolvedValueOnce({ ...hit, hit: false, pending_maneuver: true })
    const first = setup()
    await run(first.result)
    const intent = attackRoll.mock.calls[0][1]
    first.unmount()
    attackRoll.mockResolvedValueOnce({ ...hit, hit: false, pending_maneuver: false, attack_maneuver_resolved: true })
    const restored = setup()
    await run(restored.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(restored.result.current.attackNeedsRecovery).toBe(false)
    expect(sessionStorage.length).toBe(0)
  })
  it('restores a server maneuver prompt without rolling or damaging and clears a resolved local command', async () => {
    const prompt = { trigger: 'weapon_attack_roll', pending_reaction_id: 'precision-1' }
    const restored = setup({ setReactionPrompt: vi.fn(), combat: { combat_id: 'battle',
      turn_states: { hero: { pending_attack: { ...hit, hit: false, maneuver_prompt: prompt } } } } })
    await run(restored.result)
    expect(restored.deps.setReactionPrompt).toHaveBeenCalledWith(prompt)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    restored.unmount()
    attackRoll.mockResolvedValueOnce({ ...hit, hit: false, pending_maneuver: true })
    const local = setup()
    await run(local.result)
    await act(async () => local.result.current.onAttackManeuverResolved())
    expect(local.result.current.attackNeedsRecovery).toBe(false)
    expect(sessionStorage.length).toBe(0)
  })
  it('preserves a War Magic weapon attack as the same recoverable intent after a lost response', async () => {
    attackRoll.mockRejectedValueOnce(new Error('Failed to fetch'))
    const first = setup({ isRanged: true, selectedWeaponName: 'Longbow' })
    await act(async () => first.result.current.handleAttack({ useWarMagic: true }))
    const intent = attackRoll.mock.calls[0][1]
    expect(intent).toMatchObject({ use_war_magic: true, is_offhand: false, action_type: 'ranged', weapon_name: 'Longbow' })
    first.unmount()
    const retry = setup()
    await run(retry.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).toHaveBeenCalledWith('session', 'hit-1')
    expect(sessionStorage.length).toBe(0)
  })
  it('submits intent only and displays the actual attack and multi-die damage', async () => {
    const { result, deps } = setup()
    await run(result)
    expect(attackRoll).toHaveBeenCalledWith('session', {
      request_id: expect.any(String), combat_id: 'battle', expected_turn_token: '1:0:hero',
      entity_id: 'hero', target_id: 'enemy-1', action_type: 'melee', is_offhand: false,
      weapon_name: 'Greatsword', use_lucky: false, use_bardic_inspiration: false,
    })
    expect(damageRoll).toHaveBeenCalledWith('session', 'hit-1')
    expect(playAudio).toHaveBeenCalledExactlyOnceWith('hit', { eventId: 'session:combat:2' })
    expect(rollDice3D).not.toHaveBeenCalled()
    expect(deps.showDice).toHaveBeenNthCalledWith(1, expect.objectContaining({ source: 'server', result: 15 }))
    expect(deps.showDice).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'server', faces: 6, result: 7, rolls: [2, 5] }))
    expect(deps.loadCombatSnapshot).toHaveBeenCalled()
    expect(result.current.attackNeedsRecovery).toBe(false)
    expect(sessionStorage.length).toBe(0)
  })
  it.each(['precision', 'lunging'])('preserves declared %s through a lost response and remount', async (maneuver) => {
    attackRoll.mockRejectedValueOnce(new Error('Failed to fetch'))
    const first = setup()
    await act(async () => first.result.current.handleAttack({ maneuver }))
    const intent = attackRoll.mock.calls[0][1]
    expect(intent.maneuver).toBe(maneuver)
    first.unmount()
    const restored = setup({ selectedTarget: 'other', selectedWeaponName: 'Dagger' })
    await run(restored.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(damageRoll).toHaveBeenCalledExactlyOnceWith('session', 'hit-1')
    expect(sessionStorage.length).toBe(0)
  })
  it('shows the server maneuver roll without inventing or replacing weapon dice', async () => {
    attackRoll.mockResolvedValue({ ...hit, maneuver: { name: 'precision', roll: 6 } })
    const first = setup()
    await act(async () => first.result.current.handleAttack({ maneuver: 'precision' }))
    expect(first.deps.showDice).toHaveBeenNthCalledWith(1, expect.objectContaining({ result: 15, label: '攻击检定（精准 +6）' }))
    first.unmount()
    const maneuverDamage = { name: 'lunging', faces: 8, count: 2, rolls: [3, 4], total: 7 }
    damageRoll.mockResolvedValue({ ...damage, is_crit: true, maneuver_damage: maneuverDamage })
    const second = setup()
    await act(async () => second.result.current.handleAttack({ maneuver: 'lunging' }))
    expect(second.deps.showDice).toHaveBeenLastCalledWith(expect.objectContaining({ faces: 6, rolls: [2, 5], label: '伤害骰（暴击） · 突刺 d8：3+4' }))
    expect(second.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ dice_result: expect.objectContaining({ maneuver_damage: maneuverDamage }) }))
  })
  it('keeps sweeping damage separate and applies both target snapshots', async () => {
    const sweeping = { target_id: 'enemy-2', target_name: 'Second', damage_roll: { total: 3 }, total_damage: 1 }
    damageRoll.mockResolvedValue({ ...damage, sweeping_attack: sweeping,
      target_results: [{ target_id: 'enemy-2', hp_current: 19 }] })
    const { result, deps } = setup()
    await run(result)
    const updated = deps.setCombat.mock.calls[0][0]({ combat_revision: 0,
      entities: { 'enemy-1': { hp_current: 30 }, 'enemy-2': { hp_current: 20 } } })
    expect(updated.entities['enemy-2'].hp_current).toBe(19)
    expect(deps.showDice).toHaveBeenLastCalledWith(expect.objectContaining({ rolls: [2, 5], label: '伤害骰 · 横扫：3' }))
    expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ dice_result: expect.objectContaining({ sweeping_attack: sweeping }) }))
  })
  it('presents paid primary damage while sweeping waits and confirms its receipt without replaying the die', async () => {
    const primary = { ...hit, maneuver: { name: 'sweeping' } }
    const sweeping = { target_id: 'enemy-2', target_name: 'Second', damage_roll: { total: 5 },
      total_damage: null, awaiting_damage: true }
    const paid = { ...damage, combat_revision: 4, target_new_hp: 20, sweeping_attack: sweeping }
    damageRoll.mockResolvedValueOnce({ ...paid, pending_damage: true, pending_after_damage: true,
      pending_counterspell: true, pending_defense: true, pending_save: true, reaction_prompt: null,
      target_results: [{ target_id: 'enemy-2', hp_current: 20 }] })
      .mockResolvedValueOnce({ ...paid, combat_revision: 5,
        sweeping_attack: { ...sweeping, total_damage: 2, awaiting_damage: false } })
    const combat = { combat_id: 'battle', combat_revision: 3, turn_states: { hero: { pending_attack: primary } } }
    const hook = setup({ combat, setReactionPrompt: vi.fn() })
    await run(hook.result)

    expect(hook.deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      rule_result: '实际伤害 10；主目标伤害已结算，横扫次目标等待反制法术',
      dice_result: expect.objectContaining({ sweeping_attack: sweeping }),
    }))
    const updated = hook.deps.setCombat.mock.calls[0][0]({ ...combat,
      entities: { 'enemy-1': { hp_current: 30 }, 'enemy-2': { hp_current: 20 } } })
    expect(updated.entities['enemy-1'].hp_current).toBe(20)
    expect(updated.entities['enemy-2'].hp_current).toBe(20)
    expect(hook.result.current.attackWaitingForSave).toBe(true)
    expect(JSON.parse(sessionStorage.getItem('combat-attack:session:hero:battle')).pending).toMatchObject({
      pending_damage: true, pending_after_damage: true, pending_counterspell: true, pending_defense: true,
    })
    await run(hook.result)
    expect(hook.deps.setError).toHaveBeenLastCalledWith(expect.stringContaining('横扫次目标正在等待反制法术结算'))
    expect(damageRoll).toHaveBeenCalledTimes(1)

    hook.rerender({ ...hook.deps, combat: { ...combat, combat_revision: 5, turn_states: { hero: {} } } })
    expect(hook.result.current.attackWaitingForSave).toBe(false)
    await run(hook.result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll.mock.calls).toEqual([['session', 'hit-1'], ['session', 'hit-1']])
    expect(hook.deps.showDice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ rolls: [2, 5] }))
    expect(hook.result.current.attackNeedsRecovery).toBe(false)
  })
  it('lets accepted multiplayer events own audio instead of duplicating HTTP feedback', async () => {
    const { result } = setup({ isMultiplayer: true })
    await run(result)
    expect(playAudio).not.toHaveBeenCalled()
  })
  it('does not play a hit before damage is confirmed', async () => {
    damageRoll.mockRejectedValueOnce(new Error('network lost'))
    const { result } = setup()
    await run(result)
    expect(playAudio).not.toHaveBeenCalled()
  })
  it('does not play late combat feedback after leaving the page', async () => {
    let finish
    attackRoll.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const { result, unmount } = setup()
    let flight
    act(() => { flight = result.current.handleAttack() })
    unmount()
    await act(async () => { finish(hit); await flight })
    expect(damageRoll).toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled()
  })
  it('displays server advantage and interception without a client prediction or roll', async () => {
    attackRoll.mockResolvedValue({ ...hit, hit: false, d20: 18, d20_rolls: [18, 4],
      other_roll: 4, advantage: true, defender_interception: { defender_name: 'Guard' } })
    const { result, deps } = setup()
    await run(result)
    expect(damageRoll).not.toHaveBeenCalled()
    expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ result: 18, rolls: [18, 4], count: 2 }))
    expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ dice_result: { attack: expect.objectContaining({
      defender_interception: { defender_name: 'Guard' }, advantage: true,
    }) } }))
  })
  it('sends Lucky/Bardic choices and uses the resulting resources', async () => {
    attackRoll.mockResolvedValue({ ...hit, hit: false, lucky: { spent: true },
      bardic_inspiration: { spent: true }, class_resources: { lucky_points_remaining: 1 } })
    const { result, deps } = setup({ useLuckyAttack: true, useBardicAttack: true,
      classResources: { lucky_points_remaining: 2, bardic_inspiration: { die: 'd6', uses_remaining: 1 } } })
    await run(result)
    expect(attackRoll.mock.calls[0][1]).toMatchObject({ use_lucky: true, use_bardic_inspiration: true })
    expect(deps.setClassResources).toHaveBeenCalledWith({ lucky_points_remaining: 1 })
    expect(deps.setUseLuckyAttack).toHaveBeenCalledWith(false)
    expect(deps.setUseBardicAttack).toHaveBeenCalledWith(false)
  })
  it('includes critical dice and preserves the critical smite prompt', async () => {
    damageRoll.mockResolvedValue({ ...damage, is_crit: true, critical_damage_rolls: [3, 4], can_smite: true })
    const { result, deps } = setup()
    await run(result)
    expect(deps.showDice).toHaveBeenLastCalledWith(expect.objectContaining({ rolls: [2, 5, 3, 4], result: 14 }))
    expect(deps.setSmitePrompt).toHaveBeenCalledWith(expect.objectContaining({ show: true, targetId: 'enemy-1', isCrit: true }))
  })
  it('retries a lost attack response with the same intent after remount and target changes', async () => {
    attackRoll.mockRejectedValueOnce(new Error('network lost'))
    const first = setup()
    await run(first.result)
    const intent = attackRoll.mock.calls[0][1]
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    first.unmount()
    const next = setup({ selectedTarget: 'different', canActThisTurn: false })
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(next.deps.setTurnState).not.toHaveBeenCalled()
    expect(playAudio).not.toHaveBeenCalled()
    expect(next.deps.loadCombatSnapshot).toHaveBeenCalled()
  })
  it('retries damage without making another attack even if the snapshot no longer has the hit', async () => {
    damageRoll.mockRejectedValueOnce(new Error('network lost'))
    const first = setup()
    await run(first.result)
    first.unmount()
    const next = setup({ selectedTarget: null, canActThisTurn: false })
    await run(next.result)
    expect(attackRoll).toHaveBeenCalledTimes(1)
    expect(damageRoll).toHaveBeenNthCalledWith(2, 'session', 'hit-1')
  })
  it('recovers a saved hit after controller handoff, without needing a target or human turn', async () => {
    const { result } = setup({ canActThisTurn: false, selectedTarget: null,
      combat: { combat_id: 'battle', turn_states: { hero: { pending_attack: hit } } } })
    expect(result.current.attackNeedsRecovery).toBe(true)
    await run(result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll).toHaveBeenCalledWith('session', 'hit-1')
  })
  it('recovers a paid push once its reaction finishes using only the saved damage ID', async () => {
    damageRoll.mockResolvedValueOnce({ ...damage, pending_pushing: true, pending_movement: true })
    const first = setup({ selectedTarget: null, combat: { combat_id: 'battle',
      turn_states: { hero: { pending_attack: hit } } } })
    await run(first.result)
    expect(first.result.current.attackNeedsRecovery).toBe(true)
    first.unmount()

    const restored = setup({ selectedTarget: null, canActThisTurn: false })
    await run(restored.result)
    expect(attackRoll).not.toHaveBeenCalled()
    expect(damageRoll.mock.calls).toEqual([['session', 'hit-1'], ['session', 'hit-1']])
    expect(restored.result.current.attackNeedsRecovery).toBe(false)
  })
  it('blocks simultaneous clicks before React rerenders', async () => {
    const { result } = setup()
    await act(async () => Promise.all([result.current.handleAttack(), result.current.handleAttack()]))
    expect(attackRoll).toHaveBeenCalledTimes(1)
    expect(damageRoll).toHaveBeenCalledTimes(1)
  })
  it('clears a definitively rejected intent so a corrected action gets a fresh ID', async () => {
    attackRoll.mockRejectedValueOnce(Object.assign(new Error('invalid target'), { status: 409 }))
    const { result } = setup()
    await run(result)
    expect(result.current.attackNeedsRecovery).toBe(false)
    await run(result)
    expect(attackRoll.mock.calls[0][1].request_id).not.toBe(attackRoll.mock.calls[1][1].request_id)
  })
  it('does not reuse an uncertain request in another battle or for another actor', async () => {
    attackRoll.mockRejectedValueOnce(new Error('network'))
    const first = setup()
    await run(first.result)
    const other = setup({ playerId: 'other' })
    expect(other.result.current.attackNeedsRecovery).toBe(false)
    const next = setup({ combat: { ...first.deps.combat, combat_id: 'battle-2' } })
    expect(next.result.current.attackNeedsRecovery).toBe(false)
  })
  it('does not write late results onto another selected actor', async () => {
    let finish
    attackRoll.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { result, deps, rerender } = setup()
    let request
    act(() => { request = result.current.handleAttack() })
    rerender({ ...deps, playerId: 'other' })
    await act(async () => { finish(hit); await request })
    expect(deps.setTurnState).not.toHaveBeenCalled()
    expect(damageRoll).not.toHaveBeenCalled()
    expect(deps.processingRef.current).toBe(false)
  })
  it('saves the offhand choice and recovers it after remount even from the main attack button', async () => {
    attackRoll.mockRejectedValueOnce(new Error('response lost'))
    const first = setup({ isRanged: true })
    await act(async () => first.result.current.handleAttack({ isOffhand: true }))
    const intent = attackRoll.mock.calls[0][1]
    expect(intent).toMatchObject({ is_offhand: true, action_type: 'melee', weapon_name: null })
    first.unmount()
    const next = setup({ selectedTarget: 'other', selectedWeaponName: 'Longbow' })
    await run(next.result)
    expect(attackRoll.mock.calls[1][1]).toEqual(intent)
    expect(next.deps.loadCombatSnapshot).toHaveBeenCalled()
  })

})
