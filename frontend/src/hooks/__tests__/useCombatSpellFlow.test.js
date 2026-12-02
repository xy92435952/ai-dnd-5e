import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
const { spellRoll, spellConfirm, rollDice3D } = vi.hoisted(() => ({ spellRoll: vi.fn(), spellConfirm: vi.fn(), rollDice3D: vi.fn() }))
vi.mock('../../api/client', () => ({ gameApi: { spellRoll, spellConfirm } }))
vi.mock('../../utils/diceRoller', () => ({ rollDice3D }))
import { useCombatSpellFlow } from '../useCombatSpellFlow'

const spell = { name: '魔法飞弹', type: 'damage' }

it('recovers the exact chosen battle disguise and self-target instead of the selected opponent', async () => {
  const disguise = { name:'易容术',name_en:'Disguise Self',type:'utility',target_type:'self',level:1 }
  const p = props()
  p.playerSpellSlots = {} // The authorized picker can be fresher than the combat snapshot.
  const choice = { appearance:{ height_inches:-4,build:'slimmer',outfit:'custom',
    appearance_description:'系一条蓝色面巾，穿前襟有三枚铜扣的短衣' },resource:'slot' }
  spellRoll.mockRejectedValueOnce(new Error('lost response'))
  const first = renderHook(() => useCombatSpellFlow(p))
  await act(() => first.result.current.handleCastSpell(disguise,1,{ disguise_cast:choice }))
  const original = spellRoll.mock.calls[0][1]
  expect(original).toMatchObject({ target_id:'p',target_ids:['p'],disguise_cast:choice })
  first.unmount()
  const second = renderHook(() => useCombatSpellFlow(p))
  await act(() => second.result.current.handleCastSpell())
  expect(spellRoll.mock.calls[1][1]).toEqual(original)
  expect(spellConfirm).toHaveBeenCalledExactlyOnceWith('s','pending',{})
})

it('reuses the exact Minor Illusion placement after losing the declaration response', async () => {
  const illusion = { name: '次级幻象', name_en: 'Minor Illusion', level: 0, type: 'utility' }
  const p = props()
  p.combat.entity_positions = { p: { x: 5, y: 5, z: 0 } }
  const placement = { mode: 'image', option_id: 'chair', point: { x: 6, y: 5, z: 5 } }
  spellRoll.mockRejectedValueOnce(new Error('lost response'))
  const first = renderHook(() => useCombatSpellFlow(p))
  await act(() => first.result.current.handleCastSpell(illusion, 0, { illusion_placement: placement }))
  const intent = spellRoll.mock.calls[0][1]
  expect(intent.illusion_placement).toEqual(placement)
  expect(intent.target_id).toBeNull()
  expect(intent.target_ids).toEqual([])
  first.unmount()
  const second = renderHook(() => useCombatSpellFlow(p))
  await act(() => second.result.current.handleCastSpell())
  expect(spellRoll.mock.calls[1][1]).toEqual(intent)
  expect(spellConfirm).toHaveBeenCalledExactlyOnceWith('s', 'pending', {})
})

it('replays the original two targets and metamagic after a lost healing proposal', async () => {
  const cure = { name: '治愈创伤', name_en: 'Cure Wounds', level: 1, type: 'heal', range: 1 }
  const p = props()
  p.combat.entities.p = { ...p.combat.entities.p, char_class: 'Sorcerer', level: 3,
    class_resources: { metamagic_known: ['twinned'], sorcery_points: 2 },
    derived: { artificer_initiate_casting: { spell: cure.name, component_status: null,
      options: [{ level: 2, resource: 'artificer_initiate_slot', remaining: 1 }],
    } } }
  p.combat.entities.q = { id: 'q', hp_current: 1 }
  p.combat.entity_positions = { p: { x: 4, y: 5 }, q: { x: 5, y: 5, z: 5 } }
  const placement = { metamagic: 'twinned', target_ids: ['q', 'p'], spell_resource: 'artificer_initiate_slot' }
  const first = renderHook(() => useCombatSpellFlow(p))
  await act(() => first.result.current.handleCastSpell(cure, 2, { ...placement, target_ids: ['q', 'q'] }))
  expect(spellRoll).not.toHaveBeenCalled()
  expect(p.setError).toHaveBeenCalledWith('请选择两个不同的孪生目标')

  spellRoll.mockRejectedValueOnce(new Error('lost response'))
  await act(() => first.result.current.handleCastSpell(cure, 2, placement))
  const original = spellRoll.mock.calls[0][1]
  expect(original).toMatchObject({ ...placement, target_id: 'q', spell_level: 2 })
  first.unmount()
  const second = renderHook(() => useCombatSpellFlow({ ...p, selectedTarget: 'p' }))
  await act(() => second.result.current.handleCastSpell())
  expect(spellRoll.mock.calls[1][1]).toEqual(original)
  expect(spellConfirm).toHaveBeenCalledExactlyOnceWith('s', 'pending', {})
})

it('keeps the original Orb element after a lost preparation and remount', async () => {
  const orb = { name: '繁彩球', name_en: 'Chromatic Orb', level: 1, type: 'damage' }
  const p = props()
  spellRoll.mockRejectedValueOnce(new Error('network'))
  const first = renderHook(() => useCombatSpellFlow(p))
  await act(() => first.result.current.handleCastSpell(orb, 1, { spell_damage_type: 'thunder' }))
  const original = spellRoll.mock.calls[0][1]
  expect(original.spell_damage_type).toBe('thunder')
  first.unmount()
  const second = renderHook(() => useCombatSpellFlow(p))
  await act(() => second.result.current.handleCastSpell(orb, 1, { spell_damage_type: 'fire' }))
  expect(spellRoll.mock.calls[1][1]).toEqual(original)
  expect(rollDice3D).not.toHaveBeenCalled()
})

it('does not create a fresh Orb command without an element', async () => {
  const p = props()
  const { result } = renderHook(() => useCombatSpellFlow(p))
  await act(() => result.current.handleCastSpell({ name: '繁彩球', name_en: 'Chromatic Orb', level: 1, type: 'damage' }, 1))
  expect(spellRoll).not.toHaveBeenCalled()
  expect(p.setError).toHaveBeenCalledWith(expect.stringContaining('伤害类型'))
})
function props(extra = {}) {
  return {
    sessionId: 's', playerId: 'p', selectedTarget: 'e', isProcessing: false, processingRef: { current: false },
    combat: { combat_id: 'b', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'p' }],
      entities: { p: { id: 'p', hp_current: 20 }, e: { id: 'e', is_enemy: true, hp_current: 20 } } },
    ...Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState', 'setCombat',
      'setPlayerSpellSlots', 'setClassResources', 'addLog', 'setSelectedTarget', 'setCombatOver', 'showDice',
      'loadCombatSnapshot', 'setUseBardicSpellSave'].map(key => [key, vi.fn()])), ...extra,
  }
}
beforeEach(() => {
  vi.resetAllMocks()
  sessionStorage.clear()
  spellRoll.mockResolvedValue({ pending_spell_id: 'pending', spell_name: spell.name, damage_dice: '2d6' })
  spellConfirm.mockResolvedValue({ narration: '法术命中', target_id: 'e', target_new_hp: 13,
    remaining_slots: { '1st': 1 }, turn_state: { action_used: true },
    dice_detail: { base_roll: { notation: '2d6', rolls: [3, 4], total: 7 } } })
})
describe('authoritative spell flow', () => {
  it('preserves the newly selected delayed-spell target across retries', async () => {
    const initial = props()
    const choice = { pending_spell_id: 'late-cast', spell_name: spell.name, available: true, target_ids: ['old'] }
    const p = { ...initial, combat: { ...initial.combat, turn_states: { p: { slow_spell_completions: [choice] } } } }
    const view = renderHook(() => useCombatSpellFlow(p))
    spellConfirm.mockRejectedValueOnce(new Error('lost response'))
    await act(() => view.result.current.handleCastSpell(undefined, undefined, {
      delayedSpellId: choice.pending_spell_id, completionTargetIds: ['replacement'],
    }))
    await act(() => view.result.current.handleCastSpell())
    expect(spellConfirm.mock.calls).toEqual(Array(2).fill(['s', choice.pending_spell_id,
      { completionTargetIds: ['replacement'] }]))
    expect(spellRoll).not.toHaveBeenCalled()
  })

  it('sends only the saved delayed-spell confirmation and can replay after a lost response', async () => {
    const initial = props()
    const choice = { pending_spell_id: 'complete-missile', spell_name: spell.name, available: true }
    const p = { ...initial, combat: { ...initial.combat, turn_states: {
      p: { slow_spell_completions: [choice, { ...choice, pending_spell_id: 'too-soon', available: false }] },
    } } }
    const first = renderHook(() => useCombatSpellFlow(p))
    await act(() => first.result.current.handleCastSpell(undefined, undefined, { delayedSpellId: 'too-soon' }))
    expect(spellConfirm).not.toHaveBeenCalled()
    spellConfirm.mockRejectedValueOnce(new Error('lost response'))
    await act(() => first.result.current.handleCastSpell(undefined, undefined, { delayedSpellId: choice.pending_spell_id }))
    expect(first.result.current.spellNeedsRecovery).toBe(true)
    first.unmount()
    const second = renderHook(() => useCombatSpellFlow(p))
    await act(() => second.result.current.handleCastSpell())
    expect(spellConfirm.mock.calls).toEqual([['s', choice.pending_spell_id, {}], ['s', choice.pending_spell_id, {}]])
    expect(spellRoll).not.toHaveBeenCalled()
    expect(second.result.current.spellNeedsRecovery).toBe(false)
  })

  it.each([false, true])('clears only the matching delayed completion from realtime or a reload (%s)', async reload => {
    const initial = props()
    const choice = { pending_spell_id: 'ally-countered', spell_name: spell.name, available: true }
    const waiting = { ...initial.combat, combat_revision: 5, turn_states: {
      p: { slow_spell_completions: [choice] },
    } }
    const create = combat => renderHook(({ snapshot }) => useCombatSpellFlow({ ...initial, combat: snapshot }),
      { initialProps: { snapshot: combat } })
    let view = create(waiting)
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt', pending_counterspell: true })
    await act(() => view.result.current.handleCastSpell(undefined, undefined, { delayedSpellId: choice.pending_spell_id }))
    const key = 'combat-spell:s:p:b'
    expect(view.result.current.spellWaiting).toBe(true)
    expect(sessionStorage.getItem(key)).not.toBeNull()
    const unrelated = { ...waiting, combat_revision: 6, turn_states: {
      p: { action_used: true, completed_slow_spell_ids: ['different'] },
      ally: { completed_slow_spell_ids: [choice.pending_spell_id] },
    } }
    view.rerender({ snapshot: unrelated })
    expect(view.result.current.spellWaiting).toBe(true)
    const settled = { ...waiting, combat_revision: 7, turn_states: {
      p: { action_used: true, completed_slow_spell_ids: [choice.pending_spell_id] },
    } }
    if (reload) {
      view.unmount()
      view = create(settled)
    } else {
      view.rerender({ snapshot: settled })
    }
    expect(view.result.current.spellWaiting).toBe(false)
    expect(view.result.current.spellNeedsRecovery).toBe(false)
    expect(sessionStorage.getItem(key)).toBeNull()
    view.rerender({ snapshot: { ...settled, combat_revision: 8, turn_states: {} } })
    expect(view.result.current.spellNeedsRecovery).toBe(false)
    expect(spellConfirm).toHaveBeenCalledExactlyOnceWith('s', choice.pending_spell_id, {})
    expect(spellRoll).not.toHaveBeenCalled()
  })

  it.each([
    ['ordinary components', {}, {}, '言语成分', false],
    ['authoritative Subtle material check', { spell_subtle_material_status: {
      '5e_2014:spell:chromatic-orb': '缺少施法材料：钻石',
    } }, {}, '缺少施法材料：钻石'],
    ['spent action', {}, { action_used: true }, '本回合动作已使用'],
    ['armor restriction', { spell_casting_block_reason: '没有重甲熟练，不能施法' }, {}, '没有重甲熟练'],
    ['wild shape', { class_resources: { wild_shape_active: true } }, {}, '野性变身'],
    ['unlearned metamagic', { class_resources: { metamagic_known: ['quickened', 'extended'] } }, {}, '尚未学会精妙法术'],
    ['insufficient points', { class_resources: { sorcery_points: 0 } }, {}, '术法点不足'],
  ])('does not bypass %s at submission', async (_label, overrides, turn, reason, subtle = true) => {
    const id = '5e_2014:spell:chromatic-orb'
    const orb = { name: '繁彩球', name_en: 'Chromatic Orb', level: 1, type: 'damage', casting_time: 'action',
      component_definition: { spell_id: id, components: ['V', 'S', 'M'] } }
    const p = props({ playerSpellSlots: { '1st': 1 } })
    p.combat.entities.p = { ...p.combat.entities.p, char_class: 'Sorcerer', level: 3,
      spell_material_status: { [id]: '此法术需要言语成分，沉默时无法施放。' },
      spell_subtle_material_status: { [id]: null }, ...overrides,
      class_resources: { metamagic_known: ['subtle', 'extended'], sorcery_points: 1, ...overrides.class_resources } }
    p.combat.turn_states = { p: turn }
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(orb, 1,
      { metamagic: subtle ? 'subtle' : '', spell_damage_type: 'fire' }))
    expect(p.setError).toHaveBeenCalledExactlyOnceWith(expect.stringContaining(reason))
    expect(spellRoll).not.toHaveBeenCalled()
    expect(spellConfirm).not.toHaveBeenCalled()
  })
  it('preserves the saved result identity and role for HTTP and recovered spell receipts', async () => {
    spellConfirm.mockResolvedValue({ narration: '法术命中', log_id: 'saved-result', log_role: 'companion_Wizard' })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.addLog).toHaveBeenCalledWith(expect.objectContaining({
      id: 'saved-result', role: 'companion_Wizard', content: '法术命中',
    }))
  })
  it('shows the attack only after the counter chain resolves, including a refreshed command', async () => {
    spellRoll.mockResolvedValue({ pending_spell_id: 'deferred', spell_attack_required: true, attack_roll: null })
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt', pending_save: true })
    const p = props()
    const first = renderHook(() => useCombatSpellFlow(p))
    await act(() => first.result.current.handleCastSpell(spell, 1))
    expect(p.showDice).not.toHaveBeenCalled()
    first.unmount()
    spellConfirm.mockResolvedValueOnce({ narration: '未命中', damage: 0,
      dice_detail: { attack_roll: { d20: 4, d20_rolls: [14, 4] }, total: 0 } })
    const second = renderHook(() => useCombatSpellFlow(p))
    await act(() => second.result.current.handleCastSpell())
    expect(spellRoll).toHaveBeenCalledTimes(1)
    expect(spellConfirm.mock.calls.map(call => call[1])).toEqual(['deferred', 'deferred'])
    expect(p.showDice).toHaveBeenCalledTimes(1)
    expect(p.showDice).toHaveBeenCalledWith(expect.objectContaining({ result: 4, rolls: [14, 4], count: 2 }))
  })
  it('never displays attack dice for a countered new spell', async () => {
    spellRoll.mockResolvedValue({ pending_spell_id: 'deferred', spell_attack_required: true, attack_roll: null })
    spellConfirm.mockResolvedValue({ narration: '被反制', damage: 0, dice_detail: { counterspelled: true } })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.showDice).not.toHaveBeenCalled()
  })
  it('restores a paid Counterspell wait from the server without starting another spell', () => {
    const p = props()
    p.combat.turn_states = { p: { action_used: true, pending_spell: {
      pending_spell_id: 'paid-counter', spell_name: '魔法飞弹', spell_level: 1,
      pending_counterspell: true, slot_already_consumed: true,
    } } }
    const hook = renderHook(() => useCombatSpellFlow(p))
    expect(hook.result.current.spellWaiting).toBe(true)
    expect(spellRoll).not.toHaveBeenCalled()
    expect(spellConfirm).not.toHaveBeenCalled()
  })
  it('restores an unfinished ray from the server and waits through arrival and target choice on the same cast', async () => {
    const p = props({ canActThisTurn: false })
    p.combat.turn_states = { p: { action_used: true, pending_spell: {
      pending_spell_id: 'paid-rays', spell_name: '灼热射线', spell_level: 2,
      slot_already_consumed: true, pending_defense: false, pending_concentration: false,
      ray_index: 1, ray_targets: ['e', 'e', 'e'],
    } } }
    const first = renderHook(() => useCombatSpellFlow(p))
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt', return_spell: true, pending_save: true,
      reaction_prompt: null, banishment_return: { pending_reaction_id: 'arrival-save' },
      dice_detail: { rays: [{ index: 1, attack_roll: { d20: 15 } }] } })
    await act(() => first.result.current.handleCastSpell())
    expect(first.result.current.spellWaiting).toBe(true)
    expect(p.showDice).not.toHaveBeenCalled()
    expect(p.addLog).not.toHaveBeenCalled()
    first.unmount()
    const restored = props({ canActThisTurn: false })
    const second = renderHook(() => useCombatSpellFlow(restored))
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt', return_spell: true,
      reaction_prompt: { trigger: 'ray_target_choice', reactor_character_id: 'p' },
      banishment_return: { pending_reaction_id: null } })
    await act(() => second.result.current.handleCastSpell())
    expect(second.result.current.spellWaiting).toBe(true)
    spellConfirm.mockResolvedValueOnce({ action: 'spell', return_spell: true, pending_save: false,
      reaction_prompt: null, narration: '第一束结算，停止剩余射线',
      dice_detail: { rays: [{ index: 1, attack_roll: { d20: 15 },
        dice_detail: { base_roll: { rolls: [3, 3], total: 6 } } }] } })
    await act(() => second.result.current.handleCastSpell())
    expect(spellRoll).not.toHaveBeenCalled()
    expect(spellConfirm.mock.calls).toEqual(Array(3).fill(['s', 'paid-rays', {}]))
    expect(restored.showDice).toHaveBeenCalledTimes(2)
    expect(restored.addLog).toHaveBeenCalledTimes(1)
    expect(restored.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(second.result.current.spellWaiting).toBe(false)
    expect(second.result.current.spellNeedsRecovery).toBe(false)
  })
  it('recovers an already completed cast while its return reaction waits, including after remount', async () => {
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt', return_spell: true, pending_save: true,
      pending_spell_id: 'pending', banishment_return: { pending_reaction_id: 'arrival-save' },
      reaction_prompt: null, damage: 7, remaining_slots: { '1st': 1 } })
    const p = props()
    const first = renderHook(() => useCombatSpellFlow(p))
    await act(() => first.result.current.handleCastSpell(spell, 1))
    expect(first.result.current.spellWaiting).toBe(true)
    expect(p.addLog).not.toHaveBeenCalled()
    first.unmount()
    // The cast is complete, so the refreshed server snapshot has no pending_spell.
    const restored = props({ canActThisTurn: false })
    restored.combat.turn_states = { p: { action_used: true } }
    const second = renderHook(() => useCombatSpellFlow(restored))
    expect(second.result.current.spellWaiting).toBe(true)
    expect(second.result.current.spellNeedsRecovery).toBe(true)
    spellConfirm.mockResolvedValueOnce({ action: 'spell', return_spell: true, pending_save: false,
      banishment_return: { pending_reaction_id: null }, reaction_prompt: null,
      narration: '法术与返场结算完成', damage: 7,
      dice_detail: { base_roll: { notation: '2d6', rolls: [3, 4], total: 7 } } })
    await act(() => second.result.current.handleCastSpell())
    expect(spellRoll).toHaveBeenCalledTimes(1)
    expect(spellConfirm.mock.calls[1]).toEqual(spellConfirm.mock.calls[0])
    expect(restored.setPlayerSpellSlots).not.toHaveBeenCalled()
    expect(restored.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(restored.addLog).toHaveBeenCalledTimes(1)
    expect(second.result.current.spellNeedsRecovery).toBe(false)
    expect(second.result.current.spellWaiting).toBe(false)
  })
  it('restores a defensive wait from the server and confirms a blocked hit without rolling new dice', async () => {
    const p = props({ canActThisTurn: false })
    p.combat.turn_states = { p: { pending_spell: { pending_spell_id: 'paid-cast', pending_defense: true,
      slot_already_consumed: true, spell_name: '电击抓握', spell_level: 0 } } }
    const { result } = renderHook(() => useCombatSpellFlow(p))
    expect(result.current.spellWaiting).toBe(true)
    expect(result.current.spellNeedsRecovery).toBe(true)
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt', pending_defense: true })
    await act(() => result.current.handleCastSpell())
    expect(p.showDice).not.toHaveBeenCalled()
    spellConfirm.mockResolvedValueOnce({ damage: 0, dice_detail: { hit: false, total: 0 },
      narration: '护盾挡下攻击', turn_state: { action_used: true }, remaining_slots: { '1st': 3 } })
    await act(() => result.current.handleCastSpell())
    expect(spellRoll).not.toHaveBeenCalled()
    expect(spellConfirm.mock.calls[1]).toEqual(spellConfirm.mock.calls[0])
    expect(p.showDice).not.toHaveBeenCalled()
    expect(rollDice3D).not.toHaveBeenCalled()
    expect(p.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })
  it('displays original absorb dice and critical extra dice without rerolling them locally', async () => {
    spellConfirm.mockResolvedValue({ narration: '近战法术命中', caster_state: { class_resources: {} }, dice_detail: {
      base_roll: { notation: '1d8', rolls: [5], total: 5 },
      hit_rider_rolls: [
        { notation: '2d6', rolls: [3, 4], total: 7, label: '吸收元素附加伤害' },
        { notation: '2d6', rolls: [1, 6], total: 7, label: '吸收元素附加伤害' },
      ],
    } })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.showDice).toHaveBeenCalledTimes(3)
    expect(p.showDice).toHaveBeenNthCalledWith(2, expect.objectContaining({ source: 'server', faces: 6,
      count: 2, rolls: [3, 4], result: 7, label: '吸收元素附加伤害' }))
    expect(p.showDice).toHaveBeenNthCalledWith(3, expect.objectContaining({ rolls: [1, 6] }))
    expect(p.setClassResources).toHaveBeenCalledWith({})
    expect(rollDice3D).not.toHaveBeenCalled()
  })
  it('animates the server feint die separately from spell damage', async () => {
    spellConfirm.mockResolvedValue({ narration: '命中', dice_detail: {
      base_roll: { notation: '1d10', rolls: [5], total: 5 },
      maneuver_damage: { name: 'feinting', faces: 8, count: 1, rolls: [6], total: 6, label: '佯攻攻击优势骰' },
    } })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', faces: 8,
      count: 1, rolls: [6], result: 6, label: '佯攻攻击优势骰' }))
    expect(rollDice3D).not.toHaveBeenCalled()
  })
  it('sends intent and displays server damage without local random rolls', async () => {
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(spellRoll).toHaveBeenCalledWith('s', expect.objectContaining({ request_id: expect.any(String),
      combat_id: 'b', expected_turn_token: '1:0:p', caster_id: 'p', spell_name: spell.name, target_ids: ['e'] }))
    expect(spellConfirm).toHaveBeenCalledWith('s', 'pending', {})
    expect(p.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', result: 7, rolls: [3, 4] }))
    expect(rollDice3D).not.toHaveBeenCalled()
    expect(p.setPlayerSpellSlots).toHaveBeenCalledWith({ '1st': 1 })
    expect(p.setCombat.mock.calls[0][0](p.combat).entities.e.hp_current).toBe(13)
    expect(p.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(result.current.spellNeedsRecovery).toBe(false)
  })
  it('shows server advantage dice and confirms a miss so its cost is retained', async () => {
    spellRoll.mockResolvedValue({ pending_spell_id: 'pending', spell_attack_required: true, hit: false,
      attack_roll: { d20: 4, d20_rolls: [14, 4], disadvantage: true } })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', result: 4, rolls: [14, 4], count: 2 }))
    expect(spellConfirm).toHaveBeenCalledTimes(1)
    expect(rollDice3D).not.toHaveBeenCalled()
  })
  it('preserves the intent id when prepare acknowledgement is lost', async () => {
    spellRoll.mockRejectedValueOnce(new Error('network'))
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1, { metamagic: 'quickened' }))
    expect(spellRoll.mock.calls[0][1].metamagic).toBe('quickened')
    expect(result.current.spellNeedsRecovery).toBe(true)
    await act(() => result.current.handleCastSpell())
    expect(spellRoll.mock.calls[1]).toEqual(spellRoll.mock.calls[0])
    expect(spellConfirm).toHaveBeenCalledTimes(1)
  })
  it('resumes confirmation after remount without preparing another spell', async () => {
    spellConfirm.mockRejectedValueOnce(new Error('lost acknowledgement'))
    const p = props()
    const first = renderHook(() => useCombatSpellFlow(p))
    await act(() => first.result.current.handleCastSpell(spell, 1))
    first.unmount()
    const next = renderHook(() => useCombatSpellFlow(p))
    expect(next.result.current.spellNeedsRecovery).toBe(true)
    await act(() => next.result.current.handleCastSpell())
    expect(spellRoll).toHaveBeenCalledTimes(1)
    expect(spellConfirm.mock.calls[1]).toEqual(spellConfirm.mock.calls[0])
  })
  it('recovers a server pending spell and its saved confirmation choice', async () => {
    const p = props({ canActThisTurn: false })
    p.combat.turn_states = { p: { pending_spell: { pending_spell_id: 'restored',
      confirmation_payload: { use_bardic_inspiration: true, bardic_target_id: 'p' } } } }
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell())
    expect(spellRoll).not.toHaveBeenCalled()
    expect(spellConfirm).toHaveBeenCalledWith('s', 'restored', { useBardicInspiration: true, bardicTargetId: 'p' })
  })
  it('retains waiting commands until another controller resolves the save', async () => {
    spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt' })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(result.current.spellWaiting).toBe(true)
    expect(p.setPlayerSpellSlots).not.toHaveBeenCalled()
    await act(() => result.current.handleCastSpell())
    expect(spellRoll).toHaveBeenCalledTimes(1)
    expect(result.current.spellWaiting).toBe(false)
  })
  it('blocks duplicate clicks while the command is in flight', async () => {
    let resolve
    spellRoll.mockReturnValue(new Promise(done => { resolve = done }))
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(async () => {
      const first = result.current.handleCastSpell(spell, 1)
      await result.current.handleCastSpell(spell, 1)
      resolve({ pending_spell_id: 'pending' })
      await first
    })
    expect(spellRoll).toHaveBeenCalledTimes(1)
  })
  it('displays actual wild magic checks and effects instead of re-rolling', async () => {
    spellConfirm.mockResolvedValue({ narration: 'surge', wild_magic_check: { d20: 1, triggered: true, surge_roll: 8 },
      wild_magic_surge: { effect: 'surge effect' } })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', result: 1 }))
    expect(p.addLog).toHaveBeenCalledWith(expect.objectContaining({ content: '野蛮魔法涌动 #8：surge effect' }))
    expect(rollDice3D).not.toHaveBeenCalled()
  })
  it('sends a Bardic choice without a die value', async () => {
    const p = props({ useBardicSpellSave: true, selectedTarget: 'p' })
    p.combat.entities.p.class_resources = { bardic_inspiration: { die: 'd8', uses_remaining: 1 } }
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell({ ...spell, save: 'dex' }, 0))
    expect(spellConfirm).toHaveBeenCalledWith('s', 'pending', { useBardicInspiration: true, bardicTargetId: 'p' })
    expect(rollDice3D).not.toHaveBeenCalled()
  })
  it('leaves Laughter Bardic Inspiration to the authoritative defender prompt', async () => {
    const p = props({ useBardicSpellSave: true, selectedTarget: 'p' })
    p.combat.entities.p.class_resources = { bardic_inspiration: { die: 'd8', uses_remaining: 1 } }
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell({ ...spell, name: '塔莎狂笑术',
      name_en: 'Hideous Laughter', save: 'wis' }, 0))
    expect(spellConfirm).toHaveBeenCalledWith('s', 'pending', {})
    expect(rollDice3D).not.toHaveBeenCalled()
  })
  it('merges resurrection state from the authoritative result', async () => {
    spellConfirm.mockResolvedValue({ narration: 'restored', resurrection_results: [{ target_id: 'p',
      hp_current: 1, conditions: [], death_saves: { successes: 0, failures: 0 }, is_dead: false }] })
    const p = props()
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(p.setCombat.mock.calls[0][0](p.combat).entities.p.hp_current).toBe(1)
  })
  it('collects AoE occupants and rejects empty ground', async () => {
    const p = props({ selectedTarget: null, aoeHover: '6_5' })
    p.combat.entity_positions = { p: { x: 5, y: 5 }, e: { x: 6, y: 5 } }
    const area = { name: '火球术', type: 'damage', aoe: true, desc: '半径5尺爆炸' }
    const { result, rerender } = renderHook(value => useCombatSpellFlow(value), { initialProps: p })
    await act(() => result.current.handleCastSpell(area, 3))
    expect(spellRoll.mock.calls[0][1].target_ids).toEqual(['p', 'e'])
    spellRoll.mockClear()
    rerender({ ...p, aoeHover: '12_12' })
    await act(() => result.current.handleCastSpell(area, 3))
    expect(spellRoll).not.toHaveBeenCalled()
    expect(p.setError).toHaveBeenCalledWith('法术范围内没有可结算目标')
  })
  it('does not start a new spell without turn control', async () => {
    const p = props({ canActThisTurn: false })
    const { result } = renderHook(() => useCombatSpellFlow(p))
    await act(() => result.current.handleCastSpell(spell, 1))
    expect(spellRoll).not.toHaveBeenCalled()
  })
})

it('keeps the original full dart allocation when a Magic Missile proposal is retried', async () => {
  const missile = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', range: 24 }
  const p = props()
  p.combat.entities.b = { id: 'b', hp_current: 20, is_enemy: true }
  spellRoll.mockRejectedValueOnce(new Error('network'))
  const { result } = renderHook(() => useCombatSpellFlow(p))
  await act(() => result.current.handleCastSpell(missile, 1, { target_ids: ['e', 'b', 'e'] }))
  const intent = spellRoll.mock.calls[0][1]
  expect(intent.target_ids).toEqual(['e', 'b', 'e'])
  expect(intent.ray_targeting).toBeUndefined()
  await act(() => result.current.handleCastSpell(missile, 1, { target_ids: ['b', 'b', 'b'] }))
  expect(spellRoll.mock.calls[1][1]).toEqual(intent)
})

it('retries the same ordered ray allocation and displays server dice per ray', async () => {
  const rays = { name: '灼热射线', name_en: 'Scorching Ray', level: 2, type: 'damage', damage_dice: '2d6' }
  const p = props()
  p.combat.entities.b = { id: 'b', hp_current: 20, is_enemy: true }
  spellRoll.mockRejectedValueOnce(new Error('network'))
  const { result } = renderHook(() => useCombatSpellFlow(p))
  await act(() => result.current.handleCastSpell(rays, 2, { target_ids: ['e', 'b', 'e'] }))
  const intent = spellRoll.mock.calls[0][1]
  expect(intent.target_ids).toEqual(['e', 'b', 'e'])
  spellConfirm.mockResolvedValueOnce({ narration: '射线完成', dice_detail: { rays: [
    { index: 1, attack_roll: { d20: 14 }, dice_detail: { base_roll: { rolls: [2, 3], total: 5 } } },
    { index: 2, attack_roll: { d20: 1 }, dice_detail: {} },
    { index: 3, attack_roll: { d20: 20 }, dice_detail: { base_roll: { rolls: [3, 3], total: 6 }, crit_rolls: [{ rolls: [2, 2], total: 4 }] } },
  ] } })
  await act(() => result.current.handleCastSpell(rays, 2, { target_ids: ['b', 'b', 'b'] }))
  expect(spellRoll.mock.calls[1][1]).toEqual(intent)
  expect(p.showDice.mock.calls.map(([die]) => die.label)).toEqual([
    '第 1 束法术攻击', '第 1 束火焰伤害', '第 2 束法术攻击',
    '第 3 束法术攻击', '第 3 束火焰伤害', '第 3 束火焰伤害',
  ])
  expect(rollDice3D).not.toHaveBeenCalled()
})

it.each([
  ['sequential', ['e'], 'planned', ['e', 'f', 'e']],
  ['planned', ['e', 'f', 'e'], 'sequential', ['f']],
])('retries the original %s ray request after a lost response and remount', async (mode, targets, otherMode, otherTargets) => {
  const rays = { name: '灼热射线', name_en: 'Scorching Ray', level: 2, type: 'damage', damage_dice: '2d6' }
  const p = props()
  p.combat.entities.f = { id: 'f', hp_current: 20, is_enemy: true }
  spellRoll.mockRejectedValueOnce(new Error('network'))
  const first = renderHook(() => useCombatSpellFlow(p))
  await act(() => first.result.current.handleCastSpell(rays, 2, { target_ids: targets, ray_targeting: mode }))
  const intent = spellRoll.mock.calls[0][1]
  expect(intent).toMatchObject({ target_ids: targets, ray_targeting: mode })
  first.unmount()
  const second = renderHook(() => useCombatSpellFlow(p))
  spellConfirm.mockResolvedValueOnce({ action: 'reaction_prompt' })
  await act(() => second.result.current.handleCastSpell(rays, 2, { target_ids: otherTargets, ray_targeting: otherMode }))
  expect(spellRoll.mock.calls[1]).toEqual(['s', intent])
  expect(p.loadCombatSnapshot).toHaveBeenCalled()
})

it.each(['planned', 'sequential'])('retries a legacy saved %s ray without adding an unsent field', async mode => {
  const intent = { request_id: 'old-ray', combat_id: 'b', expected_turn_token: '1:0:p',
    caster_id: 'p', spell_name: '灼热射线', spell_level: 2, target_id: 'e',
    target_ids: mode === 'planned' ? ['e', 'f', 'e'] : ['e'] }
  sessionStorage.setItem('combat-spell:s:p:b', JSON.stringify({
    intent: { ...intent, ray_targeting: mode }, options: {},
  }))
  const p = props({ canActThisTurn: false })
  const { result } = renderHook(() => useCombatSpellFlow(p))
  await act(() => result.current.handleCastSpell())
  expect(spellRoll.mock.calls).toEqual([['s', intent]])
})


it('persists the selected banishment targets through a lost preparation response', async () => {
  const spell = { name: '驱逐术', name_en: 'Banishment', type: 'utility', save: 'cha', level: 4, range: 12 }
  const p = props()
  p.combat.entities.f = { id: 'f', hp_current: 30 }
  p.combat.entity_positions = { p: { x: 1, y: 1 }, e: { x: 5, y: 1 }, f: { x: 6, y: 1 } }
  spellRoll.mockRejectedValueOnce(new Error('Failed to fetch'))
  const mounted = renderHook(() => useCombatSpellFlow(p))
  await act(() => mounted.result.current.handleCastSpell(spell, 5, { target_ids: ['e', 'f'] }))
  const original = spellRoll.mock.calls[0][1]
  expect(original.target_ids).toEqual(['e', 'f'])
  mounted.unmount()
  const restored = renderHook(() => useCombatSpellFlow({ ...p, selectedTarget: null }))
  await act(() => restored.result.current.handleCastSpell())
  expect(spellRoll.mock.calls[1][1]).toEqual(original)
  expect(rollDice3D).not.toHaveBeenCalled()
})


it('submits only the chosen Slow targets, preserving the face and origin option', async () => {
  const slow = { name: '缓慢术', name_en: 'Slow', type: 'control', level: 3, aoe: true }
  const p = props({ playerSpellSlots: { '3rd': 1 } })
  p.combat.entity_positions = { p: { x: 6, y: 4 }, e: { x: 8, y: 5 }, spare: { x: 8, y: 6 } }
  p.combat.entities.spare = { id: 'spare', hp_current: 30, is_enemy: true }
  const { result } = renderHook(() => useCombatSpellFlow(p))
  const placement = { aoe_center: '7_5_40:top', area_include_origin: false }
  await act(() => result.current.handleCastSpell(slow, 3, placement))
  expect(spellRoll).not.toHaveBeenCalled()
  await act(() => result.current.handleCastSpell(slow, 3, { ...placement, target_ids: ['e'] }))
  expect(spellRoll).toHaveBeenCalledExactlyOnceWith('s', expect.objectContaining({
    ...placement, target_id: 'e', target_ids: ['e'], spell_level: 3,
  }))
})
