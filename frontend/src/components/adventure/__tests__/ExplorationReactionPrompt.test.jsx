import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ExplorationReactionPrompt from '../ExplorationReactionPrompt'


function prompt() {
  return {
    type: 'feather_fall',
    trap_name: 'Hidden Pit',
    reactor_character_name: 'Lyra',
    target_character_name: 'Scout',
    available_reactions: [{
      type: 'feather_fall',
      slot_level: '1st',
      cost: '1st spell slot + reaction',
      damage_prevented: 9,
    }],
  }
}


describe('ExplorationReactionPrompt', () => {
  it('keeps four exploration Shield choices distinct and previews the saved attack', () => {
    const onResolve = vi.fn()
    const slot = { type: 'shield', label: '护盾术（1环）', cost: '反应 + 1环法术位', spell_slot_level: 1 }
    const feat = { type: 'shield', label: '护盾术（魔法学徒）', cost: '反应 + 魔法学徒次数',
      shield_source: 'magic_initiate', resource_source: 'magic_initiate' }
    const options = [
      slot,
      feat,
      { ...slot, label: '精妙护盾术（1环）', cost: `${slot.cost} + 1术法点`, metamagic: 'subtle' },
      { ...feat, label: '精妙护盾术（魔法学徒）', cost: `${feat.cost} + 1术法点`, metamagic: 'subtle' },
    ].map(option => ({ ...option, attack_total: 17, old_ac: 13, new_ac: 18, blocked_attack: true }))
    const saved = { id: 'dart-shield', type: 'shield', trap_name: '毒镖陷阱', reactor_character_name: '术士',
      attack_total: 17, target_ac: 13, options }
    const { rerender } = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const dialog = screen.getByRole('dialog', { name: '探索陷阱：护盾术' })
    expect(dialog).toHaveTextContent('攻击总值 17 · 原 AC 13')
    const findButton = choice => within(dialog).getByRole('button', { name: name => name.startsWith(choice.label) })
    const buttons = options.map(findButton)
    expect(buttons[3]).toHaveTextContent('魔法学徒次数 + 1术法点')
    expect(buttons[3]).toHaveTextContent('AC 13 → 18')
    expect(buttons[3]).toHaveTextContent('本次攻击将未命中')
    const refreshed = { ...saved, options: [...options].reverse() }
    rerender(<ExplorationReactionPrompt prompt={refreshed} onResolve={onResolve} />)
    expect(onResolve).not.toHaveBeenCalled()
    options.forEach((choice, index) => {
      const button = findButton(choice)
      expect(button).toBe(buttons[index])
      fireEvent.click(button)
      expect(onResolve).toHaveBeenLastCalledWith('shield', refreshed, choice)
    })
    fireEvent.click(within(dialog).getByRole('button', { name: '放弃护盾术' }))
    expect(onResolve).toHaveBeenLastCalledWith('decline', refreshed)

    const stillHit = { ...slot, attack_total: 20, new_ac: 18, old_ac: 13, blocked_attack: false }
    rerender(<ExplorationReactionPrompt prompt={{ ...saved, attack_total: undefined, target_ac: undefined,
      options: [stillHit], can_decline: false }} disabled onResolve={onResolve} />)
    expect(dialog).toHaveTextContent('攻击总值 20 · 原 AC 13')
    expect(findButton(stillHit)).toHaveTextContent('本次攻击仍命中')
    expect(findButton(stillHit)).toBeDisabled()
    expect(within(dialog).getByRole('button', { name: '放弃护盾术' })).toBeDisabled()
  })

  it('chooses up to five falling creatures without requiring the first listed creature', () => {
    const onResolve = vi.fn()
    const targets = Array.from({ length: 6 }, (_, i) => ({ id: `fall-${i}`, name: `同伴 ${i}` }))
    const saved = { id: 'group-fall', type: 'feather_fall', reactor_character_name: 'Lyra',
      max_targets: 5, falling_targets: targets }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const cast = screen.getByRole('button', { name: '施放羽落术' })
    expect(cast).toBeDisabled()
    const boxes = screen.getAllByRole('checkbox')
    boxes.slice(1).forEach(box => fireEvent.click(box))
    expect(boxes[0]).toBeDisabled()
    fireEvent.click(cast)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', saved, { target_ids: targets.slice(1).map(row => row.id) })
  })

  it('shows why a saved world return offers Feather Fall before the player chooses', () => {
    const onResolve = vi.fn()
    const prompt = {
      id: 'explore:world-return-fall:recovered', type: 'feather_fall', trigger: 'fall_damage', max_targets: 1,
      reactor_character_name: '窄屏羽落法师',
      context: '断桥返场者返回后开始坠落，可在落地前施放羽落术。',
      falling_targets: [{ id: 'returning', name: '断桥返场者' }],
      options: [{ type: 'feather_fall', spell_slot_level: 4, cost: '反应 + 4环法术位' }],
    }
    const { rerender } = render(<ExplorationReactionPrompt prompt={prompt} onResolve={onResolve} />)
    const dialog = screen.getByRole('dialog', { name: '羽落术' })
    expect(within(dialog).getByText(prompt.context)).toBeVisible()
    expect(dialog).toHaveAccessibleDescription(prompt.context)
    const checkbox = within(dialog).getByRole('checkbox', { name: '断桥返场者' })
    fireEvent.click(checkbox)
    rerender(<ExplorationReactionPrompt prompt={{ ...prompt }} onResolve={onResolve} />)
    expect(checkbox).toBeChecked()
    fireEvent.click(within(dialog).getByRole('button', { name: /^施放羽落术 · 4环/ }))
    expect(onResolve).toHaveBeenCalledWith('feather_fall', prompt,
      { target_ids: ['returning'], spell_slot_level: 4 })
  })

  it('binds either explored Feather Fall mode to the same choice of protected creatures', () => {
    const onResolve = vi.fn()
    const saved = { id: 'group-fall', type: 'feather_fall', reactor_character_name: '术士', max_targets: 5,
      falling_targets: [{ id: 'ally-1', name: '同伴甲' }, { id: 'ally-2', name: '同伴乙' }],
      options: [{ type: 'feather_fall', cost: '反应 + 1环法术位', slot_level: '1st' },
        { type: 'feather_fall', metamagic: 'subtle', cost: '反应 + 1环法术位 + 1术法点', slot_level: '1st' }] }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const subtle = screen.getByRole('button', { name: /^施放精妙羽落术/ })
    const ordinary = screen.getByRole('button', { name: /^施放羽落术/ })
    expect(subtle).toBeDisabled()
    expect(ordinary).toBeDisabled()
    expect(screen.getAllByRole('checkbox')).toHaveLength(2)
    fireEvent.click(screen.getByRole('checkbox', { name: '同伴乙' }))
    expect(subtle).toHaveTextContent('1术法点')
    expect(subtle).toHaveTextContent('仍须提供材料')
    expect(onResolve).not.toHaveBeenCalled()
    fireEvent.click(subtle)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', saved, { target_ids: ['ally-2'], metamagic: 'subtle' })
    fireEvent.click(ordinary)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', saved, { target_ids: ['ally-2'] })
  })

  it('passes the chosen Feather Fall slot for both grouped and saved single falls', () => {
    const onResolve = vi.fn()
    const slot = level => ({ type: 'feather_fall', label: `施放羽落术 · ${level}环`,
      spell_slot_level: level, cost: `反应 + ${level}环法术位` })
    const options = [slot(1), slot(4)]
    const grouped = { id: 'fall', type: 'feather_fall', falling_targets: [{ id: 'ally', name: '同伴' }], options }
    const { rerender } = render(<ExplorationReactionPrompt prompt={grouped} onResolve={onResolve} />)
    fireEvent.click(screen.getByRole('checkbox', { name: '同伴' }))
    fireEvent.click(screen.getByRole('button', { name: /施放羽落术 · 4环/ }))
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', grouped, { target_ids: ['ally'], spell_slot_level: 4 })
    const single = { id: 'single-fall', type: 'feather_fall', options,
      available_reactions: options.map(option => ({ ...option, damage_prevented: 9 })) }
    rerender(<ExplorationReactionPrompt prompt={single} onResolve={onResolve} />)
    const dialog = screen.getByRole('dialog', { name: 'Feather Fall' })
    const low = within(dialog).getByRole('button', { name: /施放羽落术 · 1环/ })
    const high = within(dialog).getByRole('button', { name: /施放羽落术 · 4环/ })
    expect(low).toHaveTextContent('反应 + 1环法术位')
    expect(high).toHaveTextContent('反应 + 4环法术位')
    expect(within(dialog).queryByText('Costs 反应 + 1环法术位')).not.toBeInTheDocument()
    fireEvent.click(high)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', single, { spell_slot_level: 4 })
    fireEvent.click(low)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', single, { spell_slot_level: 1 })
  })

  it('sends the projected Magic Initiate Feather Fall source and Subtle mode from the exploration group', () => {
    const onResolve = vi.fn()
    const feat = { type: 'feather_fall', label: '施放羽落术（魔法学徒）', feather_fall_source: 'magic_initiate',
      resource_source: 'magic_initiate', uses_remaining: 1, cost: '反应 + 魔法学徒次数' }
    const saved = { id: 'fall-group', type: 'feather_fall', falling_targets: [{ id: 'ally', name: '同伴' }],
      options: [feat, { ...feat, label: '施放精妙羽落术（魔法学徒）', metamagic: 'subtle', cost: `${feat.cost} + 1术法点` }] }
    const { rerender } = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const ordinary = screen.getByRole('button', { name: /^施放羽落术（魔法学徒）/ })
    const subtle = screen.getByRole('button', { name: /^施放精妙羽落术（魔法学徒）/ })
    expect(subtle).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '同伴' }))
    expect(subtle).toHaveTextContent('1术法点')
    expect(onResolve).not.toHaveBeenCalled()
    fireEvent.click(subtle)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', saved,
      { target_ids: ['ally'], feather_fall_source: 'magic_initiate', metamagic: 'subtle' })
    fireEvent.click(ordinary)
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', saved,
      { target_ids: ['ally'], feather_fall_source: 'magic_initiate' })

    const legacy = { ...saved, falling_targets: undefined, options: undefined, available_reactions: [feat] }
    rerender(<ExplorationReactionPrompt prompt={legacy} onResolve={onResolve} />)
    expect(onResolve).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByRole('button', { name: /^施放羽落术（魔法学徒）/ }))
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', legacy, { feather_fall_source: 'magic_initiate' })
  })

  it('presents free Artificer Initiate and each of its Feather Fall slot ranks separately', () => {
    const onResolve = vi.fn()
    const free = { type: 'feather_fall', feather_fall_source: 'artificer_initiate' }
    const slot = { type: 'feather_fall', feather_fall_source: 'artificer_initiate_slot' }
    const prompt = { id: 'fall', type: 'feather_fall', falling_targets: [{ id: 'ally', name: '同伴' }],
      options: [free, { ...slot, spell_slot_level: 1 }, { ...slot, spell_slot_level: 4 }] }
    render(<ExplorationReactionPrompt prompt={prompt} onResolve={onResolve} />)
    fireEvent.click(screen.getByRole('checkbox', { name: '同伴' }))
    fireEvent.click(screen.getByRole('button', { name: /奇械师入门免费次数/ }))
    expect(onResolve).toHaveBeenLastCalledWith('feather_fall', prompt,
      { target_ids: ['ally'], feather_fall_source: 'artificer_initiate' })
    for (const level of [1, 4]) {
      fireEvent.click(screen.getByRole('button', { name: new RegExp(`奇械师入门） · ${level}环`) }))
      expect(onResolve).toHaveBeenLastCalledWith('feather_fall', prompt,
        { target_ids: ['ally'], feather_fall_source: 'artificer_initiate_slot', spell_slot_level: level })
    }
  })

  it('shows a saved exploration Counterspell and submits its exact slot or decline', () => {
    const onResolve = vi.fn()
    const saved = { id: 'world-counter', type: 'counterspell', reactor_character_name: 'Lyra',
      context: '正在施放吸收元素（4环）。', options: [
        { spell_slot_level: 3, label: '反制法术（3环）', cost: '反应 + 3环法术位', effect: '施法属性检定 DC 14' },
        { spell_slot_level: 4, label: '反制法术（4环）', cost: '反应 + 4环法术位', effect: '自动反制' },
      ] }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    expect(screen.getByRole('dialog', { name: '反制法术' })).toHaveTextContent('正在施放吸收元素（4环）')
    expect(screen.getByRole('button', { name: /反制法术（3环）/ })).toHaveTextContent('DC 14')
    fireEvent.click(screen.getByRole('button', { name: /反制法术（4环）/ }))
    expect(onResolve).toHaveBeenLastCalledWith('counterspell', saved, saved.options[1])
    fireEvent.click(screen.getByRole('button', { name: '放弃反制' }))
    expect(onResolve).toHaveBeenLastCalledWith('decline', saved)
  })

  it('retains and submits distinct same-tier exploration Counterspell buttons', () => {
    const onResolve = vi.fn()
    const ordinary = { spell_slot_level: 3, label: '反制法术（3环）', cost: '反应 + 3环法术位' }
    const subtle = { ...ordinary, metamagic: 'subtle', label: '精妙反制法术（3环）', cost: '反应 + 3环法术位 + 1点术法点' }
    const saved = { id: 'world-counter', type: 'counterspell', reactor_character_name: '术士', options: [ordinary, subtle] }
    const { rerender } = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const subtleButton = screen.getByRole('button', { name: /^精妙反制法术（3环）/ })
    const ordinaryButton = screen.getByRole('button', { name: /^反制法术（3环）/ })
    expect(subtleButton).toHaveTextContent(subtle.cost)
    const reordered = { ...saved, options: [subtle, ordinary] }
    rerender(<ExplorationReactionPrompt prompt={reordered} onResolve={onResolve} />)
    expect(screen.getByRole('button', { name: /^精妙反制法术（3环）/ })).toBe(subtleButton)
    expect(screen.getByRole('button', { name: /^反制法术（3环）/ })).toBe(ordinaryButton)
    fireEvent.click(subtleButton)
    expect(onResolve).toHaveBeenLastCalledWith('counterspell', reordered, subtle)
    fireEvent.click(ordinaryButton)
    expect(onResolve).toHaveBeenLastCalledWith('counterspell', reordered, ordinary)
    fireEvent.click(screen.getByRole('button', { name: '放弃反制' }))
    expect(onResolve).toHaveBeenLastCalledWith('decline', reordered)
  })

  it('shows the saved return hazard and sends the selected Absorb Elements slot', () => {
    const onResolve = vi.fn()
    const saved = { id: 'return-absorb', type: 'absorb_elements', reactor_character_name: 'Lyra',
      context: '返场火焰伤害尚未结算。', damage_before: 12, damage_after: 6, options: [
        { spell_slot_level: 1, label: '一环吸收元素' },
        { spell_slot_level: 3, label: '三环吸收元素', extra_damage_dice: '3d6' },
      ] }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    expect(screen.getByRole('dialog', { name: '返场危险：吸收元素' })).toHaveTextContent(saved.context)
    expect(screen.getByRole('dialog', { name: '返场危险：吸收元素' })).toHaveTextContent('预计造成 12 点伤害，吸收后为 6 点')
    const third = screen.getByRole('button', { name: /三环吸收元素/ })
    expect(third).toHaveTextContent('期限内入战，下回合首次近战命中额外 3d6 伤害')
    fireEvent.click(third)
    expect(onResolve).toHaveBeenLastCalledWith('absorb_elements', saved, saved.options[1])
    fireEvent.click(screen.getByRole('button', { name: '放弃吸收' }))
    expect(onResolve).toHaveBeenLastCalledWith('decline', saved)
  })

  it('preserves a projected Subtle Absorb Elements option and its ordinary counterpart at the same tier', () => {
    const onResolve = vi.fn()
    const ordinary = { type: 'absorb_elements', spell_slot_level: 3, label: '吸收元素 · 3环', cost: '反应 + 3环法术位' }
    const subtle = { ...ordinary, metamagic: 'subtle', label: '精妙吸收元素 · 3环', cost: '反应 + 3环法术位 + 1术法点' }
    const saved = { id: 'return-absorb', type: 'absorb_elements', reactor_character_name: '术士', options: [ordinary, subtle] }
    const { rerender } = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const subtleButton = screen.getByRole('button', { name: /^精妙吸收元素 · 3环/ })
    const ordinaryButton = screen.getByRole('button', { name: /^吸收元素 · 3环/ })
    expect(subtleButton).toHaveTextContent(subtle.cost)
    const reordered = { ...saved, options: [subtle, ordinary] }
    rerender(<ExplorationReactionPrompt prompt={reordered} onResolve={onResolve} />)
    expect(screen.getByRole('button', { name: /^精妙吸收元素 · 3环/ })).toBe(subtleButton)
    expect(screen.getByRole('button', { name: /^吸收元素 · 3环/ })).toBe(ordinaryButton)
    fireEvent.click(subtleButton)
    expect(onResolve).toHaveBeenLastCalledWith('absorb_elements', reordered, subtle)
    fireEvent.click(ordinaryButton)
    expect(onResolve).toHaveBeenLastCalledWith('absorb_elements', reordered, ordinary)
  })

  it('keeps Magic Initiate Absorb Elements and the same-tier exploration slots as four independent choices', () => {
    const onResolve = vi.fn()
    const slot = { type: 'absorb_elements', spell_slot_level: 1, label: '吸收元素 · 1环', cost: '反应 + 1环法术位' }
    const feat = { ...slot, label: '吸收元素 · 魔法学徒', cost: '反应 + 魔法学徒次数',
      absorb_elements_source: 'magic_initiate', resource_source: 'magic_initiate' }
    const subtle = option => ({ ...option, label: `精妙${option.label}`, cost: `${option.cost} + 1术法点`, metamagic: 'subtle' })
    const options = [slot, feat, subtle(slot), subtle(feat)]
    const saved = { id: 'trap-absorb', type: 'absorb_elements', trigger: 'trap_damage', options }
    const { rerender } = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const dialog = screen.getByRole('dialog', { name: '探索陷阱：吸收元素' })
    const buttonFor = option => within(dialog).getByRole('button', { name: name => name.startsWith(option.label) })
    const original = options.map(buttonFor)
    const updated = { ...saved, options: [...options].reverse() }
    rerender(<ExplorationReactionPrompt prompt={updated} onResolve={onResolve} />)
    expect(onResolve).not.toHaveBeenCalled()
    options.forEach((option, index) => {
      const button = buttonFor(option)
      expect(button).toBe(original[index])
      expect(button).toHaveTextContent(option.cost)
      fireEvent.click(button)
      expect(onResolve).toHaveBeenLastCalledWith('absorb_elements', updated, option)
    })
    fireEvent.click(within(dialog).getByRole('button', { name: '放弃吸收' }))
    expect(onResolve).toHaveBeenLastCalledWith('decline', updated)
  })

  it('keeps each Artificer Initiate Absorb Elements rank tied to its own button across refresh', () => {
    const onResolve = vi.fn()
    const [free, first, third] = [
      { label: '吸收元素 · 奇械师入门', cost: '专长次数', absorb_elements_source: 'artificer_initiate', spell_slot_level: 1 },
      { label: '吸收元素 · 奇械师入门 · 1环', cost: '1环法术位', absorb_elements_source: 'artificer_initiate_slot', spell_slot_level: 1 },
      { label: '吸收元素 · 奇械师入门 · 3环', cost: '3环法术位', absorb_elements_source: 'artificer_initiate_slot', spell_slot_level: 3 },
    ].map(option => ({ type: 'absorb_elements', ...option }))
    const saved = { id: 'trap', type: 'absorb_elements', trigger: 'trap_damage', options: [free, first, third] }
    const { rerender } = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const firstButton = screen.getByRole('button', { name: /奇械师入门 · 1环/ })
    const thirdButton = screen.getByRole('button', { name: /奇械师入门 · 3环/ })
    const refreshed = { ...saved, options: [third, free, first] }
    rerender(<ExplorationReactionPrompt prompt={refreshed} onResolve={onResolve} />)
    expect(screen.getByRole('button', { name: /奇械师入门 · 1环/ })).toBe(firstButton)
    expect(screen.getByRole('button', { name: /奇械师入门 · 3环/ })).toBe(thirdButton)
    fireEvent.click(thirdButton)
    expect(onResolve).toHaveBeenLastCalledWith('absorb_elements', refreshed, third)
  })

  it('shows the trap outcome and the chosen slot’s melee damage', () => {
    const onResolve = vi.fn()
    const saved = { id: 'trap-absorb', type: 'absorb_elements', trigger: 'trap_damage',
      trap_name: '火炉阀门', damage_before: 3, damage_after: 3, options: [
        { spell_slot_level: 3, label: '三环吸收元素', extra_damage_dice: '3d6' },
      ] }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const dialog = screen.getByRole('dialog', { name: '探索陷阱：吸收元素' })
    expect(dialog).toHaveTextContent('火炉阀门预计造成 3 点伤害，吸收后为 3 点')
    const slot = screen.getByRole('button', { name: /三环吸收元素.*3d6/ })
    fireEvent.click(slot)
    expect(onResolve).toHaveBeenCalledWith('absorb_elements', saved, saved.options[0])
  })

  it('explains that a concentration choice cannot charge the injury again', () => {
    const onResolve = vi.fn()
    const saved = { type: 'indomitable', save_kind: 'concentration', damage_applied: 25,
      reactor_character_name: '战士', context: 'Web专注豁免失败。',
      options: [{ type: 'indomitable', label: '重掷原骰', cost: '消耗1次不屈' }] }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    const dialog = screen.getByRole('dialog', { name: '维持专注：不屈' })
    expect(dialog).toHaveTextContent('已受到25点伤害')
    expect(dialog).toHaveTextContent('不会再次扣除生命值')
    expect(dialog).not.toHaveTextContent('选择完成后才结算伤害')
    fireEvent.click(screen.getByRole('button', { name: '保留原豁免结果' }))
    expect(onResolve).toHaveBeenCalledWith('decline', saved)
  })
  it('offers either original d20 for Indomitable and locks all choices during recovery', () => {
    const onResolve = vi.fn()
    const saved = { type: 'indomitable', id: 'save-1', reactor_character_name: '战士',
      context: '劣势，两颗d20为1、18；选一颗重掷。', options: [
        { type: 'indomitable', label: '重掷采用的d20（1）', indomitable_die: 'used', cost: '消耗1次不屈' },
        { type: 'indomitable', label: '重掷另一颗d20（18）', indomitable_die: 'other', cost: '消耗1次不屈' }] }
    const view = render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    expect(screen.getByRole('dialog', { name: '探索豁免：不屈' })).toHaveTextContent('不消耗动作或反应')
    fireEvent.click(screen.getByRole('button', { name: /重掷另一颗/ }))
    expect(onResolve).toHaveBeenLastCalledWith('indomitable', saved, saved.options[1])
    fireEvent.click(screen.getByRole('button', { name: '保留原豁免结果' }))
    expect(onResolve).toHaveBeenLastCalledWith('decline', saved)
    view.rerender(<ExplorationReactionPrompt prompt={{ ...saved, retry_pending: true }} onResolve={onResolve} />)
    expect(screen.queryByRole('button', { name: '保留原豁免结果' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重试上次探索选择' }))
    expect(onResolve).toHaveBeenLastCalledWith()
  })
  it('renders Feather Fall cost and submits accept or decline choices', () => {
    const onResolve = vi.fn()
    render(<ExplorationReactionPrompt prompt={prompt()} onResolve={onResolve} />)

    const dialog = screen.getByRole('dialog', { name: 'Feather Fall' })
    expect(dialog).toHaveClass('exploration-reaction-prompt')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveAttribute('aria-labelledby', 'exploration-reaction-prompt-title')
    expect(dialog).toHaveAttribute(
      'aria-describedby',
      'exploration-reaction-prompt-body exploration-reaction-prompt-meta exploration-reaction-prompt-outcomes',
    )
    expect(screen.getByText('Feather Fall')).toHaveAttribute('id', 'exploration-reaction-prompt-title')
    expect(screen.getByText(/can protect/)).toHaveAttribute('id', 'exploration-reaction-prompt-body')
    expect(screen.getByText(/Prevents 9 fall damage/)).toBeInTheDocument()
    expect(screen.getByText('Costs 1st spell slot + reaction')).toBeInTheDocument()
    expect(screen.getByText('Costs 1st spell slot + reaction').parentElement).toHaveAttribute('id', 'exploration-reaction-prompt-meta')
    const outcomes = screen.getByLabelText('Reaction outcome preview')
    expect(outcomes).toHaveAttribute('id', 'exploration-reaction-prompt-outcomes')
    expect(outcomes).toHaveTextContent('Cast prevents 9 fall damage.')
    expect(outcomes).toHaveTextContent('Decline lets Scout take the saved fall damage.')

    fireEvent.click(screen.getByRole('button', { name: /Cast Feather Fall/ }))
    fireEvent.click(screen.getByRole('button', { name: /Decline/ }))

    expect(onResolve).toHaveBeenNthCalledWith(1, 'feather_fall', expect.objectContaining({
      reactor_character_name: 'Lyra',
    }))
    expect(onResolve).toHaveBeenNthCalledWith(2, 'decline', expect.any(Object))
  })

  it('keeps both decisions disabled while the prompt is blocked', () => {
    const onResolve = vi.fn()
    render(<ExplorationReactionPrompt prompt={prompt()} disabled onResolve={onResolve} />)

    const cast = screen.getByRole('button', { name: /Cast Feather Fall/ })
    const decline = screen.getByRole('button', { name: /Decline/ })

    expect(cast).toBeDisabled()
    expect(decline).toBeDisabled()

    fireEvent.click(cast)
    fireEvent.click(decline)

    expect(onResolve).not.toHaveBeenCalled()
  })

  it('casts the server-offered single-target Subtle Feather Fall with one click', () => {
    const onResolve = vi.fn()
    const saved = { ...prompt(), id: 'single-fall', options: [
      { type: 'feather_fall', metamagic: 'subtle', cost: '反应 + 1环法术位 + 1术法点', slot_level: '1st' },
    ] }
    render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
    expect(screen.getByRole('dialog', { name: 'Feather Fall' })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Cast Feather Fall/ })).not.toBeInTheDocument()
    expect(onResolve).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /^施放精妙羽落术/ }))
    expect(onResolve).toHaveBeenCalledExactlyOnceWith('feather_fall', saved, { metamagic: 'subtle' })
  })
})

it('keeps the original exploration check when the grant is gone', () => {
  const onResolve = vi.fn()
  const saved = { id: 'paid-check', type: 'bardic_counterspell_check', target_id: 'caster',
    context: '原诗人激励骰已不可用，可保留原检定。', check_roll: { d20: 9, total: 12 }, options: [] }
  render(<ExplorationReactionPrompt prompt={saved} onResolve={onResolve} />)
  expect(screen.getByRole('dialog', { name: '反制检定：诗人激励' })).toHaveTextContent('d20 9 · 检定总值 12')
  const [keep] = screen.getAllByRole('button')
  expect(keep).toHaveAccessibleName('保留原检定')
  fireEvent.click(keep)
  expect(onResolve).toHaveBeenCalledWith('decline', saved)
})
