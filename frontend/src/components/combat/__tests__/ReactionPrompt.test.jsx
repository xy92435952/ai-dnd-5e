import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ReactionPrompt from '../ReactionPrompt'
import { getPendingReactionPrompt } from '../../../utils/combatSession'

it('keeps same-tier ordinary and Subtle Counterspell buttons stable when the server reorders them', () => {
  const onReact = vi.fn()
  const ordinary = { type: 'counterspell', spell_slot_level: 3, label: '反制法术（3环）', cost: '反应 + 3环法术位' }
  const subtle = { ...ordinary, metamagic: 'subtle', label: '精妙反制法术（3环）', cost: '反应 + 3环法术位 + 1点术法点' }
  const event = { trigger: 'spell_cast', caster_id: 'enemy', reactor_character_id: 'hero', combat_id: 'battle',
    pending_reaction_id: 'saved-counter', options: [ordinary, subtle] }
  const { rerender } = render(<ReactionPrompt prompt={event} currentCharacterId="hero" onReact={onReact} />)
  const ordinaryButton = screen.getByRole('button', { name: /^反制法术（3环）/ })
  const subtleButton = screen.getByRole('button', { name: /^精妙反制法术（3环）/ })
  expect(subtleButton).toHaveTextContent(subtle.cost)
  expect(ordinaryButton).toHaveTextContent(ordinary.cost)
  rerender(<ReactionPrompt prompt={{ ...event, options: [subtle, ordinary] }} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByRole('button', { name: /^精妙反制法术（3环）/ })).toBe(subtleButton)
  expect(screen.getByRole('button', { name: /^反制法术（3环）/ })).toBe(ordinaryButton)
  fireEvent.click(subtleButton)
  expect(onReact).toHaveBeenLastCalledWith('counterspell', 'enemy', 'hero', expect.objectContaining({ ...subtle,
    pending_reaction_id: 'saved-counter', combat_id: 'battle' }))
  fireEvent.click(ordinaryButton)
  expect(onReact.mock.calls.at(-1)[3]).not.toHaveProperty('metamagic')
})

it('shares one fall target group between the ordinary and Subtle casts and resets a fresh prompt', () => {
  const onReact = vi.fn()
  const targets = ['甲', '乙', '丙', '丁', '戊', '己'].map((name, index) => ({ id: String(index), name }))
  const prompt = {
    trigger: 'fall_damage', reactor_character_id: 'wizard', target_id: '0',
    pending_reaction_id: 'group', combat_id: 'battle', max_targets: 5, falling_targets: targets,
    options: [
      { type: 'feather_fall', label: '羽落术', cost: '反应 + 1环法术位' },
      { type: 'feather_fall', label: '精妙羽落术', cost: '反应 + 1环法术位 + 1术法点', metamagic: 'subtle' },
    ],
  }
  const { rerender } = render(<ReactionPrompt prompt={prompt} currentCharacterId="wizard" onReact={onReact} />)
  expect(screen.getByRole('button', { name: /施放羽落术/ })).toBeDisabled()
  expect(screen.getByRole('button', { name: /施放精妙羽落术/ })).toBeDisabled()
  expect(screen.getAllByRole('checkbox')).toHaveLength(targets.length)
  for (const target of targets.slice(1)) {
    fireEvent.click(screen.getByRole('checkbox', { name: target.name }))
  }
  expect(screen.getByRole('checkbox', { name: '甲' })).toBeDisabled()
  expect(onReact).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: /施放羽落术/ }))
  expect(onReact).toHaveBeenCalledWith('feather_fall', '0', 'wizard', expect.objectContaining({
    feather_fall_target_ids: ['1', '2', '3', '4', '5'], pending_reaction_id: 'group', combat_id: 'battle',
  }))
  expect(onReact.mock.calls[0][3]).not.toHaveProperty('metamagic')
  const subtle = screen.getByRole('button', { name: /^施放精妙羽落术（5 名）/ })
  expect(subtle).toHaveTextContent('1术法点')
  expect(subtle).toHaveTextContent('仍须提供材料')
  fireEvent.click(subtle)
  expect(onReact).toHaveBeenLastCalledWith('feather_fall', '0', 'wizard', expect.objectContaining({
    feather_fall_target_ids: ['1', '2', '3', '4', '5'], pending_reaction_id: 'group', combat_id: 'battle', metamagic: 'subtle',
  }))
  rerender(<ReactionPrompt prompt={{ ...prompt, pending_reaction_id: 'next' }} currentCharacterId="wizard" onReact={onReact} />)
  expect(screen.getByRole('checkbox', { name: '甲' })).toBeEnabled()
  expect(screen.getByRole('button', { name: /施放羽落术/ })).toBeDisabled()
  expect(screen.getByRole('button', { name: /施放精妙羽落术/ })).toBeDisabled()
})

it('submits the selected Feather Fall resource independently for each slot', () => {
  const onReact = vi.fn()
  const options = [1, 4].map(level => ({ type: 'feather_fall', spell_slot_level: level,
    label: '施放羽落术', cost: `反应 + ${level}环法术位` }))
  const prompt = { trigger: 'fall_damage', combat_id: 'battle', reactor_character_id: 'caster', target_id: 'ally',
    pending_reaction_id: 'fall', falling_targets: [{ id: 'ally', name: '同伴' }], options }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="caster" onReact={onReact} />)
  fireEvent.click(screen.getByRole('checkbox', { name: '同伴' }))
  fireEvent.click(screen.getByRole('button', { name: /施放羽落术 · 4环/ }))
  expect(onReact).toHaveBeenCalledWith('feather_fall', 'ally', 'caster', expect.objectContaining({
    spell_slot_level: 4, feather_fall_target_ids: ['ally'], pending_reaction_id: 'fall',
  }))
})

it('keeps four grouped Magic Initiate Feather Fall resource and mode buttons independent', () => {
  const onReact = vi.fn()
  const slot = { type: 'feather_fall', label: '施放羽落术', cost: '反应 + 1环法术位' }
  const feat = { type: 'feather_fall', label: '施放羽落术（魔法学徒）', cost: '反应 + 魔法学徒次数',
    feather_fall_source: 'magic_initiate', resource_source: 'magic_initiate', uses_remaining: 1 }
  const options = [slot, feat, { ...slot, label: '施放精妙羽落术', metamagic: 'subtle' },
    { ...feat, label: '施放精妙羽落术（魔法学徒）', metamagic: 'subtle', cost: `${feat.cost} + 1术法点` }]
  const saved = { trigger: 'fall_damage', reactor_character_id: 'caster', target_id: 'anchor', combat_id: 'battle',
    pending_reaction_id: 'fall', falling_targets: [{ id: 'anchor', name: '同伴甲' }, { id: 'chosen', name: '同伴乙' }], options }
  const { rerender } = render(<ReactionPrompt prompt={saved} currentCharacterId="caster" onReact={onReact} />)
  const names = [/^施放羽落术（1 名）/, /^施放羽落术（魔法学徒）（1 名）/,
    /^施放精妙羽落术（1 名）/, /^施放精妙羽落术（魔法学徒）（1 名）/]
  expect(screen.getAllByRole('checkbox')).toHaveLength(2)
  fireEvent.click(screen.getByRole('checkbox', { name: '同伴乙' }))
  const buttons = names.map(name => screen.getByRole('button', { name }))
  expect(buttons[3]).toHaveTextContent('1术法点')
  expect(buttons[3]).toHaveTextContent('仍须提供材料')
  const available_reactions = [...options].reverse().map(({ label, ...option }) => ({ ...option, name: label }))
  rerender(<ReactionPrompt prompt={{ ...saved, options: undefined, available_reactions }}
    currentCharacterId="caster" onReact={onReact} />)
  expect(onReact).not.toHaveBeenCalled()
  options.forEach((choice, i) => {
    const button = screen.getByRole('button', { name: names[i] })
    expect(button).toBe(buttons[i])
    fireEvent.click(button)
    const [kind, target, caster, intent] = onReact.mock.calls[i]
    expect([kind, target, caster]).toEqual(['feather_fall', 'anchor', 'caster'])
    expect(intent).toMatchObject({ feather_fall_target_ids: ['chosen'], pending_reaction_id: 'fall', combat_id: 'battle' })
    expect(intent.feather_fall_source).toBe(choice.feather_fall_source)
    expect(intent.metamagic).toBe(choice.metamagic)
  })
})

it('explains an armor-blocked reaction and leaves decline available', () => {
  const onCancel = vi.fn()
  render(<ReactionPrompt currentCharacterId="hero" onCancel={onCancel} prompt={{
    reactor_character_id: 'hero', can_react: true, options: [],
    spell_casting_block_reason: '没有重甲熟练，不能施法。', pending_reaction_id: 'armor-choice',
  }} />)
  expect(screen.getByText(/没有重甲熟练/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /放弃/ }))
  expect(onCancel).toHaveBeenCalledTimes(1)
})

it('restores a long-casting counterspell choice with slot costs and original reaction identity', () => {
  const onReact = vi.fn()
  const pending = {
    trigger: 'spell_cast', reactor_character_id: 'hero', caster_id: 'enemy-mage',
    pending_reaction_id: 'long-counter-choice', combat_id: 'battle', can_react: true,
    context: '反制可能被再次反制；已经使用的反应和法术位不会退还。',
    options: [
      { type: 'counterspell', label: '反制法术（3环）', spell_slot_level: 3,
        cost: '反应 + 3环法术位', effect: '施法属性检定 DC 14' },
      { type: 'counterspell', label: '反制法术（4环）', spell_slot_level: 4,
        cost: '反应 + 4环法术位', effect: '自动反制（仍可能被反制）' },
    ],
  }
  const prompt = getPendingReactionPrompt({ pending_spell_reaction: pending }, 'hero')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByText('施法属性检定 DC 14')).toBeInTheDocument()
  expect(screen.getByText('自动反制（仍可能被反制）')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /反制法术（4环）/ }))
  expect(onReact).toHaveBeenCalledWith('counterspell', 'enemy-mage', 'hero', expect.objectContaining({
    pending_reaction_id: 'long-counter-choice', combat_id: 'battle', spell_slot_level: 4,
  }))
})

it.each(['live', 'available-only'])('keeps ordinary and Subtle Hellish Rebuke keys distinct for both same-ring resources (%s)', projection => {
  const onReact = vi.fn()
  const spellSlot = { id: 'hellish_rebuke', type: 'hellish_rebuke', name: '地狱斥责（2环）', spell_slot_level: 2, cost: '反应 + 2环法术位' }
  const infernal = { ...spellSlot, name: '地狱斥责（地狱传承·二环）', rebuke_source: 'infernal_legacy', cost: '反应 + 地狱传承次数' }
  const options = [spellSlot, infernal, ...[spellSlot, infernal].map(option => ({
    ...option, name: `精妙${option.name}`, metamagic: 'subtle', cost: `${option.cost} + 1术法点`,
  }))]
  const snapshot = (available_reactions) => ({
    trigger: 'incoming_attack', resolution_stage: 'after_damage', pending_reaction_id: 'rebuke', combat_id: 'battle',
    reactor_character_id: 'hero', attacker_id: 'real-attacker', available_reactions,
    ...(projection === 'live' ? { options: available_reactions.map(({ type, name, spell_slot_level, rebuke_source, metamagic }) => ({
      type, label: name, spell_slot_level, ...(rebuke_source ? { rebuke_source } : {}), ...(metamagic ? { metamagic } : {}),
    })) } : {}),
  })
  const { rerender } = render(<ReactionPrompt currentCharacterId="hero" prompt={snapshot(options)} onReact={onReact} />)
  const button = option => screen.getByRole('button', { name: name => name.startsWith(option.name) })
  const originals = options.map(button)
  rerender(<ReactionPrompt currentCharacterId="hero" prompt={snapshot([...options].reverse())} onReact={onReact} />)
  options.forEach((option, index) => {
    const current = button(option)
    expect(current).toBe(originals[index])
    expect(current).toHaveTextContent(option.cost)
    fireEvent.click(current)
    const [kind, target, actor, chosen] = onReact.mock.calls[index]
    expect([kind, target, actor]).toEqual(['hellish_rebuke', 'real-attacker', 'hero'])
    expect(chosen).toMatchObject({ spell_slot_level: 2, pending_reaction_id: 'rebuke', combat_id: 'battle' })
    expect(chosen.rebuke_source).toBe(option.rebuke_source)
    if (option.metamagic) expect(chosen.metamagic).toBe(option.metamagic)
    else expect(chosen).not.toHaveProperty('metamagic')
  })
})

it('sends the selected Rebuke level and original damage trigger after refresh', () => {
  const onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger: 'incoming_attack', resolution_stage: 'after_damage', reactor_character_id: 'hero',
    attacker_id: 'enemy', pending_reaction_id: 'paid-hit', combat_id: 'battle', can_react: true,
    options: [1, 4].map(level => ({ type: 'hellish_rebuke', label: `地狱斥责（${level}环）`, spell_slot_level: level })),
    available_reactions: [1, 4].map(level => ({ type: 'hellish_rebuke', spell_slot_level: level, cost: `反应 + ${level}环法术位` })),
  } }, 'hero')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} />)
  fireEvent.click(screen.getByRole('button', { name: /地狱斥责（4环）/ }))
  expect(onReact).toHaveBeenCalledWith('hellish_rebuke', 'enemy', 'hero', expect.objectContaining({
    pending_reaction_id: 'paid-hit', combat_id: 'battle', spell_slot_level: 4,
  }))
})

it('shows Absorb Elements slots and the same-slot Subtle choice from the saved window', () => {
  const onReact = vi.fn()
  const available = [1, 3].map(level => ({
    id: 'absorb_elements', type: 'absorb_elements', spell_slot_level: level,
    cost: `反应 + ${level}环法术位`, damage_prevented: 4,
  }))
  available.push({ ...available[1], metamagic: 'subtle', cost: '反应 + 3环法术位 + 1术法点' })
  const pending = {
    trigger: 'incoming_attack', resolution_stage: 'before_damage',
    reactor_character_id: 'hero', attacker_id: 'enemy', can_react: true,
    pending_reaction_id: 'elemental-hit', combat_id: 'battle',
    incoming_damage: 8, target_hp_before_damage: 15, available_reactions: available,
    options: available.map(({ type, spell_slot_level, metamagic }) => ({
      type, spell_slot_level, ...(metamagic ? { metamagic } : {}),
      label: `${metamagic ? '精妙' : ''}吸收元素 · ${spell_slot_level}环 - 本次伤害合计 8 → 4；寒冷抗性持续到你的下回合开始；下回合首次近战命中附加 ${spell_slot_level}d6 寒冷伤害`,
    })),
  }
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: pending }, 'hero')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByRole('button', { name: /吸收元素 · 1环.*1d6/ })).toHaveTextContent('1环法术位')
  const highSlot = screen.getByRole('button', { name: /^吸收元素 · 3环.*3d6/ })
  expect(highSlot).toHaveTextContent('3环法术位')
  fireEvent.click(highSlot)
  expect(onReact).toHaveBeenCalledWith('absorb_elements', 'enemy', 'hero', expect.objectContaining({
    pending_reaction_id: 'elemental-hit', combat_id: 'battle', spell_slot_level: 3,
  }))
  expect(onReact.mock.calls[0][3]).not.toHaveProperty('metamagic')
  const subtle = screen.getByRole('button', { name: /^精妙吸收元素 · 3环.*3d6/ })
  expect(subtle).toHaveTextContent('1术法点')
  fireEvent.click(subtle)
  expect(onReact).toHaveBeenLastCalledWith('absorb_elements', 'enemy', 'hero', expect.objectContaining({
    pending_reaction_id: 'elemental-hit', combat_id: 'battle', spell_slot_level: 3, metamagic: 'subtle',
  }))
})

it('shows a hazard window before HP is applied and binds the reaction to its recipient', () => {
  const onReact = vi.fn()
  const prompt = {
    trigger: 'hazard_absorb', resolution_stage: 'before_damage',
    reactor_character_id: 'hero', target_id: 'hero', pending_reaction_id: 'lava-cell',
    combat_id: 'battle', can_react: true, is_attack: false,
    hazard_label: '熔岩格',
    incoming_damage: 8, damage_without_reaction: 8, target_hp_before_damage: 15,
    options: [{ type: 'absorb_elements', label: '吸收元素 · 3环', spell_slot_level: 3,
      damage_prevented: 4, damage_after_reaction: 4 }],
  }
  const restored = getPendingReactionPrompt({ pending_attack_reaction: prompt }, 'hero')
  expect(getPendingReactionPrompt({ pending_attack_reaction: { ...prompt, can_react: false } }, 'hero')).toBeNull()
  render(<ReactionPrompt prompt={restored} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByText('环境伤害 · 尚未扣血')).toBeInTheDocument()
  expect(screen.getByText(/熔岩格有待结算的伤害/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /吸收元素 · 3环/ }))
  expect(onReact).toHaveBeenCalledWith('absorb_elements', 'hero', 'hero', expect.objectContaining({
    pending_reaction_id: 'lava-cell', combat_id: 'battle', spell_slot_level: 3,
  }))
})

it('restores a live Magic Missile Shield prompt from the saved combat snapshot', () => {
  const onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger: 'magic_missile', resolution_stage: 'before_hit_confirmation', reactor_character_id: 'hero',
    attacker_id: 'source', pending_reaction_id: 'missile-hit', combat_id: 'battle', is_attack: false,
    can_react: true, options: [{ type: 'shield', label: '护盾术', spell_slot_level: 1 }],
    available_reactions: [{ type: 'shield', name: '护盾术', effect: '抵消本次魔法飞弹的全部伤害' }],
  } }, 'hero')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByText('魔法飞弹 · 无攻击检定')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /护盾术/ }))
  expect(onReact).toHaveBeenCalledWith('shield', 'source', 'hero', expect.objectContaining({
    pending_reaction_id: 'missile-hit', combat_id: 'battle', spell_slot_level: 1,
  }))
})

it('restores the original fall choice and submits its caster, falling target and trigger', () => {
  const onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger: 'fall_damage', reactor_character_id: 'wizard', target_id: 'falling',
    pending_reaction_id: 'drop', combat_id: 'encounter', can_react: true,
    context: '同行者开始坠落。', options: [{ type: 'feather_fall', label: '施放羽落术' }],
  } }, 'wizard')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="wizard" onReact={onReact} />)
  expect(screen.getByRole('dialog', { name: '坠落时的羽落术' })).toBeInTheDocument()
  expect(screen.getByText('坠落伤害尚未结算')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '施放羽落术' }))
  expect(onReact).toHaveBeenCalledWith('feather_fall', 'falling', 'wizard', expect.objectContaining({
    pending_reaction_id: 'drop', combat_id: 'encounter',
  }))
})

it.each(['incoming_attack', 'magic_missile'])('closes a cancelled saved %s without offering Shield', trigger => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger, resolution_stage: 'before_hit_confirmation', reactor_character_id: 'hero',
    attacker_id: 'source', pending_reaction_id: 'paid-spell', combat_id: 'battle',
    can_react: true, options: [], cancelled_action: 'spell_hit', cancellation_reason: 'participant_absent',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.getByText(/参与者已离场，本次法术不再造成伤害/)).toHaveTextContent('不消耗护盾术')
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的法术' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'paid-spell', target_id: 'source' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的法术' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each(['before_hit_confirmation', 'before_damage'])('closes an absent ray at %s and retries its saved defense', phase => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger: 'incoming_attack', resolution_stage: phase, reactor_character_id: 'hero',
    damage_source: 'spell', ray_progress: { current: 2, total: 3 }, incoming_damage: 10,
    attacker_id: 'source', target_id: 'source', pending_reaction_id: 'absent-ray', combat_id: 'battle',
    can_react: true, options: [], cancelled_action: 'ray_spell', cancellation_reason: 'participant_absent',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.getByText(/参与者已离场，本束射线不造成伤害/)).toBeInTheDocument()
  expect(screen.queryByText(/尚未扣血/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的射线' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'absent-ray', target_id: 'source' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的射线' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each(['participant_absent', 'concentration_replaced'])('closes obsolete ray concentration after %s while preserving paid damage and replacement concentration', reason => {
  const onCancel = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_indomitable: {
    trigger: 'failed_saving_throw', reactor_character_id: 'hero', target_id: 'hero',
    pending_reaction_id: 'ray-concentration', combat_id: 'battle', options: [], can_react: true,
    cancelled_action: 'concentration', cancellation_reason: reason,
    damage_applied: true, applied_damage: 10, ray_progress: { current: 2, total: 3 },
  } }, 'hero')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} />)
  expect(screen.getByText(/第 2\/3 束射线的 10 点伤害已结算/)).toHaveTextContent('不会结束当前专注')
  expect(screen.queryByText(/重掷不会撤销/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已失效的专注豁免' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'ray-concentration', target_id: 'hero' }))
})

it('closes an unpaid Rebuke opportunity without claiming a spell cost was paid', () => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger: 'incoming_attack', resolution_stage: 'after_damage', reactor_character_id: 'hero',
    attacker_id: 'source', target_id: 'source', pending_reaction_id: 'unpaid-rebuke', combat_id: 'battle',
    can_react: true, options: [], cancelled_action: 'reaction_spell_unpaid', cancellation_reason: 'participant_absent',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.getByText('此前伤害保留，斥责未发动，不消耗反应或法术位。')).toBeInTheDocument()
  expect(screen.queryByText(/已付反应、法术位保留/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已失效的斥责机会' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'unpaid-rebuke', target_id: 'source' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已失效的斥责机会' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
  expect(onReact).toHaveBeenCalledWith()
})

it('closes absent paid Rebuke damage and keeps its original uncertain defense retry', () => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: {
    trigger: 'incoming_attack', resolution_stage: 'before_damage', reactor_character_id: 'hero',
    attacker_id: 'caster', target_id: 'caster', pending_reaction_id: 'rebuke-defense', combat_id: 'battle',
    can_react: true, cancelled_action: 'reaction_spell', cancellation_reason: 'participant_absent', options: [],
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.getByText('未结算的斥责伤害已取消，先前伤害与已付反应、法术位保留。')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的地狱斥责' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'rebuke-defense', target_id: 'caster' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的地狱斥责' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each([
  ['pending_commanders_attack', 'commanders_strike'], ['pending_riposte', 'melee_attack_missed'],
])('closes an absent %s without spending another reaction and keeps uncertain retries locked', (key, trigger) => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ [key]: {
    trigger, reactor_character_id: 'hero', target_id: 'enemy', pending_reaction_id: 'saved-reaction', combat_id: 'battle',
    cancellation_reason: 'participant_absent', options: [], context: '参与者已离场，结束原攻击，保留已付成本。',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的攻击' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'saved-reaction', combat_id: 'battle' }))
  expect(onReact).not.toHaveBeenCalled()
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的攻击' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each([
  ['hazard', '结束已取消的环境伤害', '本次环境伤害已取消，原骰点和已付成本保留。'],
  ['concentration', '结束已失效的专注豁免', '旧专注等待已结束，先前伤害保留。'],
  ['reaction_spell', '结束已取消的地狱斥责', '未结算的斥责伤害已取消，先前伤害与已付反应、法术位保留。'],
])('closes absent %s choices with a specific explanation and restores the saved retry', (action, label, context) => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ reaction_used: true, pending_indomitable: {
    trigger: 'failed_saving_throw', pending_reaction_id: 'hazard-save', combat_id: 'battle', target_id: 'hero',
    cancellation_reason: 'participant_absent', cancelled_action: action, options: [],
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.getByText(context)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /重掷豁免/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: label }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'hazard-save', combat_id: 'battle' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} busy />)
  expect(screen.getByRole('button', { name: label })).toBeDisabled()
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: label })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次豁免选择' }))
  expect(onReact).toHaveBeenCalledWith()
})

it('closes a cancelled Rebuke before the bardic decision with the original request identity', () => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ reaction_used: true, pending_reaction_save: {
    trigger: 'reaction_saving_throw', pending_reaction_id: 'rebuke-save', combat_id: 'battle', target_id: 'hero',
    cancellation_reason: 'participant_absent', cancelled_action: 'reaction_spell', options: [], can_react: true,
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.queryByRole('button', { name: /使用吟游激励/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的地狱斥责' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'rebuke-save', combat_id: 'battle', target_id: 'hero' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的地狱斥责' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次豁免选择' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each(['pending_maneuver_save', 'pending_indomitable'])('closes cancelled %s without another save roll', key => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ reaction_used: true, [key]: {
    trigger: key === 'pending_indomitable' ? 'failed_saving_throw' : 'maneuver_saving_throw',
    pending_reaction_id: 'saved-save', combat_id: 'battle', target_id: 'hero',
    cancellation_reason: 'participant_absent', options: [],
    context: '攻击者或目标已离场。结束原攻击，保留原骰点和已付成本。',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.queryByRole('button', { name: /重掷豁免|使用吟游激励/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的攻击' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'saved-save', combat_id: 'battle' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的攻击' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次豁免选择' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each(['precision', 'hit', 'gwf'])('closes an absent %s movement attack with saved dice and no new choice', stage => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const prompt = getPendingReactionPrompt({ reaction_used: true, pending_movement_maneuver: {
    trigger: stage === 'gwf' ? 'weapon_damage_dice' : 'weapon_attack_roll', maneuver_stage: stage,
    pending_reaction_id: 'cancel-move', combat_id: 'battle', target_id: 'enemy',
    cancellation_reason: 'participant_absent', options: [], faces: 6,
    dice: [{ index: 0, value: 1 }, { index: 1, value: 4 }],
    context: '攻击者或目标已离场。确认结束原攻击，保留原骰点和已付成本。',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.queryByRole('button', { name: /重掷所选/ })).not.toBeInTheDocument()
  if (stage === 'gwf') expect(screen.getByRole('checkbox', { name: '第 1 颗：1 / d6' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的攻击' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'cancel-move', combat_id: 'battle' }))
  expect(onReact).not.toHaveBeenCalled()
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的攻击' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: stage === 'gwf' ? '重试上次选择' : '重试上次战技' }))
  expect(onReact).toHaveBeenCalledWith()
})

it.each([
  ['pending_attack_reaction', 'incoming_attack', 'before_hit_confirmation', false],
  ['pending_attack_reaction', 'incoming_attack', 'before_hit_confirmation', true],
  ['pending_attack_reaction', 'incoming_attack', 'before_damage', true],
  ['pending_protection', 'ally_attack_declared', 'before_attack', false],
])('restores %s (%s/%s/used=%s) after absence and locks uncertain retries', (key, trigger, stage, reactionUsed) => {
  const onCancel = vi.fn(), onReact = vi.fn()
  const context = '攻击参与者已离场，确认结束，不消耗反应或法术位。'
  const prompt = getPendingReactionPrompt({ reaction_used: reactionUsed, [key]: {
    trigger, resolution_stage: stage, reactor_character_id: 'hero', attacker_id: 'enemy', target_id: 'enemy',
    pending_reaction_id: 'absent-choice', combat_id: 'battle', can_react: true, options: [], context,
    cancellation_reason: 'participant_absent',
  } }, 'hero')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} />)
  expect(screen.getByText(context)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /护盾术|^护卫$/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '放弃反应' }))
  expect(onCancel).toHaveBeenCalledWith(expect.objectContaining({ pending_reaction_id: 'absent-choice', combat_id: 'battle' }))
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onCancel={onCancel} onReact={onReact} retryPending />)
  expect(screen.getByRole('button', { name: '放弃反应' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
  expect(onReact).toHaveBeenCalledWith()
})

it('selects individual low weapon dice including critical dice, keeps higher dice fixed, and locks an uncertain choice', () => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = getPendingReactionPrompt({ pending_weapon_dice: { trigger: 'weapon_damage_dice',
    pending_reaction_id: 'dice-1', combat_id: 'battle', target_id: 'enemy', faces: 6,
    context: '新结果必须保留；不会重掷附加伤害，不消耗反应。',
    dice: [{ index: 0, value: 1 }, { index: 1, value: 4 }, { index: 2, value: 2, critical: true }] } }, 'fighter')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="fighter" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('dialog', { name: '巨武器战斗：选择重掷骰子' })).toBeInTheDocument()
  expect(screen.getByRole('checkbox', { name: '第 2 颗：4 / d6' })).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: '第 1 颗：1 / d6' }))
  fireEvent.click(screen.getByRole('button', { name: '重掷所选 1 颗骰子' }))
  expect(onReact).toHaveBeenCalledWith('gwf_reroll', 'enemy', 'fighter', {
    pending_reaction_id: 'dice-1', combat_id: 'battle', gwf_dice: [2] })
  fireEvent.click(screen.getByRole('button', { name: '保留全部原骰' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="fighter" onReact={onReact} retryPending />)
  expect(screen.getByRole('checkbox', { name: '第 1 颗：1 / d6' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '保留全部原骰' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次选择' }))
  expect(onReact).toHaveBeenLastCalledWith()
})

it('restores a recipient-owned Rally choice and distinguishes keeping the old source', () => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const saved = { trigger: 'temporary_hp_choice', pending_reaction_id: 'rally-1', combat_id: 'battle',
    old_temporary_hp: 12, new_temporary_hp: 8, old_source_name: '艾嘉西斯之铠', target_id: 'fighter',
    context: '保留旧池会保留原来源效果，替换会结束旧池绑定效果。不消耗反应。',
    options: [{ type: 'rally_replace', label: '替换为振奋：8点临时生命' }] }
  const prompt = getPendingReactionPrompt({ pending_rally_choice: saved }, 'ally')
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="ally" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('dialog', { name: '选择临时生命' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '替换为振奋：8点临时生命' }))
  expect(onReact).toHaveBeenCalledWith('rally_replace', 'fighter', 'ally', expect.objectContaining({ pending_reaction_id: 'rally-1' }))
  fireEvent.click(screen.getByRole('button', { name: '保留原池：12点（艾嘉西斯之铠）' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="ally" retryPending onReact={onReact} />)
  expect(screen.getByRole('button', { name: '保留原池：12点（艾嘉西斯之铠）' })).toBeDisabled()
  expect(screen.queryByRole('button', { name: '替换为振奋：8点临时生命' })).not.toBeInTheDocument()
})

it.each([3, 5, 12])('offers an explicit Agathys choice against an old %s HP pool', oldHp => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: 'temporary_hp_choice', pending_reaction_id: 'agathys-1', combat_id: 'battle',
    reactor_character_id: 'mage', reactor_name: '法师', target_id: 'mage', old_temporary_hp: oldHp,
    new_temporary_hp: 5, old_source_name: '艾嘉西斯之铠',
    context: '临时生命不叠加。保留旧池会保留原来源效果；接受新池会结束旧池绑定效果，改为本次艾嘉西斯之铠。不消耗反应。',
    options: [{ type: 'temporary_hp_replace', label: '接受艾嘉西斯之铠：5点临时生命' }] }
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="mage" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('dialog', { name: '选择临时生命' })).toBeInTheDocument()
  expect(screen.getByText(prompt.context)).toBeInTheDocument()
  expect(screen.getByRole('group', { name: '临时生命选择' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '接受艾嘉西斯之铠：5点临时生命' }))
  expect(onReact).toHaveBeenCalledWith('temporary_hp_replace', 'mage', 'mage', expect.objectContaining({
    pending_reaction_id: 'agathys-1', combat_id: 'battle' }))
  const keep = `保留原池：${oldHp}点（艾嘉西斯之铠）`
  fireEvent.click(screen.getByRole('button', { name: keep }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="mage" busy onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('button', { name: keep })).toBeDisabled()
  expect(screen.getByRole('button', { name: '接受艾嘉西斯之铠：5点临时生命' })).toBeDisabled()
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="mage" retryPending onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('button', { name: keep })).toBeDisabled()
  expect(screen.queryByRole('button', { name: '接受艾嘉西斯之铠：5点临时生命' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重试上次临时生命' }))
  expect(onReact).toHaveBeenLastCalledWith()
})

it('shows a waiting temporary HP choice to another controller without decision buttons', () => {
  render(<ReactionPrompt currentCharacterId="observer" onReact={vi.fn()} prompt={{
    trigger: 'temporary_hp_choice', reactor_character_id: 'mage', reactor_name: '法师',
    options: [{ type: 'temporary_hp_replace', label: '接受艾嘉西斯之铠：5点临时生命' }],
  }} />)
  expect(screen.getByText('临时生命选择')).toBeInTheDocument()
  expect(screen.getByText('法师 正在选择临时生命')).toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

it('allows keeping the current pool when a refreshed temporary HP choice has no replacement option', () => {
  const onCancel = vi.fn()
  const prompt = { trigger: 'temporary_hp_choice', reactor_character_id: 'mage', pending_reaction_id: 'grant',
    old_temporary_hp: 12, old_source_name: '振奋', options: [] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="mage" onCancel={onCancel} />)
  expect(screen.getByText('当前无法接受新池，可以保留当前临时生命及其来源效果。')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保留原池：12点（振奋）' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('shows paid ray results and binds the next target without spending a reaction', () => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: 'ray_target_choice', reactor_character_id: 'mage',
    pending_reaction_id: 'target-choice-2', combat_id: 'battle', context: '选择下一束目标，不额外消耗动作或反应。',
    ray_results: [{ index: 1, target_id: 'a', target_state: { target_name: '敌人甲' }, attack_roll: { hit: true }, damage: 10 }],
    options: [{ type: 'ray_target', label: '射向敌人乙', target_id: 'b' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="mage" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('dialog', { name: '选择下一束射线目标' })).toBeInTheDocument()
  expect(screen.getByRole('list', { name: '已结算射线' })).toHaveTextContent('敌人甲：10 点伤害')
  fireEvent.click(screen.getByRole('button', { name: '射向敌人乙' }))
  expect(onReact).toHaveBeenCalledWith('ray_target', 'b', 'mage', expect.objectContaining({
    pending_reaction_id: 'target-choice-2', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '停止剩余射线（不退还法术位）' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('restores the paid ray aftermath and sends its saved rebuke choice', () => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: 'incoming_attack', resolution_stage: 'after_damage', damage_source: 'spell',
    spell_name: '灼热射线', ray_progress: { current: 2, total: 3 }, reactor_character_id: 'hero',
    pending_reaction_id: 'ray-after-2', combat_id: 'battle', attacker_id: 'mage', attacker_name: '法师',
    incoming_damage: 10, options: [{ type: 'hellish_rebuke', label: '地狱斥责', cost: '反应与1环法术位' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText(/灼热射线第 2\/3 束已造成 10 点伤害/)).toHaveTextContent('这次伤害不会重复结算')
  expect(screen.queryByText(/尚未扣血/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /地狱斥责/ }))
  expect(onReact).toHaveBeenCalledWith('hellish_rebuke', 'mage', 'hero', expect.objectContaining({
    pending_reaction_id: 'ray-after-2', combat_id: 'battle' }))
})

it('shows the pending ray damage and submits the same absorption choice', () => {
  const onReact = vi.fn()
  const prompt = { trigger: 'incoming_attack', resolution_stage: 'before_damage', damage_source: 'spell',
    spell_name: '灼热射线', ray_progress: { current: 2, total: 3 }, reactor_character_id: 'hero',
    pending_reaction_id: 'ray-damage-2', combat_id: 'battle', attacker_id: 'mage', attacker_name: '法师',
    incoming_damage: 10, damage_without_reaction: 10, target_hp_before_damage: 20,
    options: [{ type: 'absorb_elements', label: '吸收元素', damage_after_reaction: 5, damage_prevented: 5 }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByText(/灼热射线第 2\/3 束已命中/)).toHaveTextContent('尚未扣血')
  fireEvent.click(screen.getByRole('button', { name: /吸收元素/ }))
  expect(onReact).toHaveBeenCalledWith('absorb_elements', 'mage', 'hero', expect.objectContaining({
    pending_reaction_id: 'ray-damage-2', combat_id: 'battle' }))
})

it('lets the player keep their reaction before making an opportunity attack', () => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: 'opportunity_attack_offer', resolution_stage: 'before_attack',
    reactor_character_id: 'hero', pending_reaction_id: 'opportunity-1', combat_id: 'battle', target_id: 'foe',
    options: [{ type: 'opportunity_attack', label: '发动借机攻击', cost: '消耗反应，使用当前近战武器攻击一次' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText('借机攻击机会')).toBeInTheDocument()
  expect(screen.getByText('尚未掷攻击骰')).toBeInTheDocument()
  expect(screen.queryByLabelText('反应结果预览')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /发动借机攻击/ }))
  expect(onReact).toHaveBeenCalledWith('opportunity_attack', 'foe', 'hero', expect.objectContaining({
    pending_reaction_id: 'opportunity-1', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '忽略这次机会，保留反应' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it.each([true, false])('restores a readied post-roll Precision choice with available=%s', (available) => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: 'weapon_attack_roll', resolution_stage: 'before_attack_effect', can_react: true,
    reactor_character_id: 'hero', pending_reaction_id: 'saved-ready-roll', combat_id: 'battle', target_id: 'foe',
    context: '攻击总值17，未达到AC20。原攻击骰已保存。',
    options: available ? [{ type: 'precision_attack', label: '精准攻击', cost: '消耗1枚优势骰；不消耗额外动作或反应' }] : [] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText('攻击战技选择')).toBeInTheDocument()
  expect(screen.queryByText('尚未掷攻击骰')).not.toBeInTheDocument()
  if (available) {
    fireEvent.click(screen.getByRole('button', { name: /精准攻击/ }))
    expect(onReact).toHaveBeenCalledWith('precision_attack', 'foe', 'hero', expect.objectContaining({
      pending_reaction_id: 'saved-ready-roll', combat_id: 'battle' }))
  }
  fireEvent.click(screen.getByRole('button', { name: '不使用战技' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it.each([['spell', '法术'], ['move', '移动']])('restores a prepared %s choice without claiming an attack roll', (kind, label) => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: `readied_${kind}`, resolution_stage: 'before_ready_action', reactor_character_id: 'hero',
    pending_reaction_id: 'ready-release', combat_id: 'battle', target_id: 'foe',
    context: kind === 'spell' ? '已保留魔法飞弹；忽略后仍须维持专注。' : '按已准备的路线移动。',
    options: [{ type: `ready_${kind}`, label: `发动准备${label}`, cost: '消耗反应' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText(`准备${label}机会`)).toBeInTheDocument()
  expect(screen.queryByText('尚未掷攻击骰')).not.toBeInTheDocument()
  expect(screen.queryByLabelText('反应结果预览')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: new RegExp(`发动准备${label}`) }))
  expect(onReact).toHaveBeenCalledWith(`ready_${kind}`, 'foe', 'hero', expect.objectContaining({
    pending_reaction_id: 'ready-release', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '忽略这次触发，保留反应' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('offers a Ready trigger before dice and explains that ignoring it preserves the reaction', () => {
  const onReact = vi.fn(), onCancel = vi.fn()
  const prompt = { trigger: 'readied_attack', resolution_stage: 'before_attack', reactor_character_id: 'hero',
    pending_reaction_id: 'ready-1', combat_id: 'battle', target_id: 'foe',
    options: [{ type: 'ready_attack', label: '发动准备攻击', cost: '消耗反应' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText('准备攻击机会')).toBeInTheDocument()
  expect(screen.getByText('尚未掷攻击骰')).toBeInTheDocument()
  expect(screen.queryByLabelText('反应结果预览')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /发动准备攻击/ }))
  expect(onReact).toHaveBeenCalledWith('ready_attack', 'foe', 'hero', expect.objectContaining({ pending_reaction_id: 'ready-1' }))
  fireEvent.click(screen.getByRole('button', { name: '忽略这次触发，保留反应' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('submits the explicit Magic Missile Shield trigger and offers decline without an attack comparison', () => {
  const onReact = vi.fn()
  const onCancel = vi.fn()
  const prompt = { trigger: 'magic_missile', is_attack: false, resolution_stage: 'before_hit_confirmation',
    reactor_character_id: 'hero', pending_reaction_id: 'missile-1', combat_id: 'battle',
    attacker_id: 'mage', attacker_name: '法师', incoming_damage: 0,
    available_reactions: [{ type: 'shield', name: '护盾术', effect: '抵消本次魔法飞弹的全部伤害' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText('魔法飞弹 · 无攻击检定')).toBeInTheDocument()
  expect(screen.queryByLabelText('反应结果预览')).not.toBeInTheDocument()
  expect(screen.queryByText(/vs AC/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /护盾术/ }))
  expect(onReact).toHaveBeenCalledWith('shield', 'mage', 'hero', expect.objectContaining({
    pending_reaction_id: 'missile-1', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '放弃反应' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('offers Protection before the attack roll without inventing a damage preview', () => {
  const onReact = vi.fn()
  const onCancel = vi.fn()
  const prompt = { trigger: 'ally_attack_declared', resolution_stage: 'before_attack',
    reactor_character_id: 'guard', pending_reaction_id: 'protect-1', combat_id: 'battle',
    attacker_id: 'archer', protected_id: 'ally', context: 'Archer 即将攻击同伴。',
    options: [{ type: 'protection', label: '护卫', target_id: 'archer', cost: '消耗反应' }] }
  render(<ReactionPrompt prompt={prompt} currentCharacterId="guard" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByText('护卫：攻击前选择')).toBeInTheDocument()
  expect(screen.getByText('尚未掷攻击骰')).toBeInTheDocument()
  expect(screen.queryByLabelText('反应结果预览')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /护卫/ }))
  expect(onReact).toHaveBeenCalledWith('protection', 'archer', 'guard', expect.objectContaining({
    pending_reaction_id: 'protect-1', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '放弃反应' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('offers parry against the saved attacker with reaction and superiority-die cost', () => {
  const onReact = vi.fn()
  render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
    trigger: 'incoming_attack', resolution_stage: 'before_damage', reactor_character_id: 'hero',
    pending_reaction_id: 'incoming', combat_id: 'battle', attacker_id: 'ogre',
    available_reactions: [{ type: 'parry', name: '招架', cost: '反应 + 1枚优势骰', effect: '1d10+2降低伤害' }],
  }} />)
  expect(screen.getByText('反应 + 1枚优势骰')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /招架/ }))
  expect(onReact).toHaveBeenCalledWith('parry', 'ogre', 'hero', expect.objectContaining({
    pending_reaction_id: 'incoming', combat_id: 'battle',
  }))
})

it('keeps two same-name objects as separate disarm choices', () => {
  const onReact = vi.fn()
  render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{ trigger: 'weapon_attack_roll',
    pending_reaction_id: 'disarm', combat_id: 'battle', reactor_character_id: 'hero',
    options: ['first', 'second'].map(key => ({ type: 'disarm_attack', label: '缴械：匕首', target_id: 'enemy', maneuver_item_key: key })),
  }} />)
  fireEvent.click(screen.getAllByRole('button', { name: '缴械：匕首' })[1])
  expect(onReact).toHaveBeenCalledWith('disarm_attack', 'enemy', 'hero', expect.objectContaining({ maneuver_item_key: 'second' }))
})

describe('ReactionPrompt', () => {
  it('shows rebuke damage after its save without a fictional attack roll', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
      trigger: 'incoming_attack', is_attack: false, damage_source: 'hellish_rebuke',
      resolution_stage: 'before_damage', reactor_character_id: 'hero', attacker_id: 'ward', attacker_name: '法师',
      pending_reaction_id: 'fire', attack_roll: 0, player_ac: 15, incoming_damage: 4, damage_without_reaction: 4,
      target_hp_before_damage: 30, options: [{ type: 'absorb_elements', label: '吸收元素', damage_after_reaction: 2 }],
    }} />)
    expect(screen.getByText(/地狱斥责在豁免后造成 4 点火焰伤害/)).toBeInTheDocument()
    expect(screen.queryByText(/攻击 0 vs AC/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /吸收元素/ }))
    expect(onReact).toHaveBeenCalledWith('absorb_elements', 'ward', 'hero', expect.objectContaining({ pending_reaction_id: 'fire' }))
  })
  it('shows fixed armor retaliation without inventing an attack roll', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
      trigger: 'incoming_attack', is_attack: false, damage_source: 'armor_of_agathys',
      resolution_stage: 'before_damage', reactor_character_id: 'hero', attacker_id: 'ward', attacker_name: '法师',
      pending_reaction_id: 'cold', attack_roll: 0, player_ac: 15, incoming_damage: 10, damage_without_reaction: 10,
      target_hp_before_damage: 30, options: [{ type: 'absorb_elements', label: '吸收元素', damage_after_reaction: 5 }],
    }} />)
    expect(screen.getByText(/寒冰护甲触发 10 点固定冷冻反伤/)).toBeInTheDocument()
    expect(screen.queryByText(/攻击 0 vs AC/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /吸收元素/ }))
    expect(onReact).toHaveBeenCalledWith('absorb_elements', 'ward', 'hero', expect.objectContaining({ pending_reaction_id: 'cold' }))
  })
  it('binds Riposte to the attacker who missed', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
      trigger: 'melee_attack_missed', reactor_character_id: 'hero', pending_reaction_id: 'riposte-1',
      context: 'Enemy 的近战攻击未命中你。', options: [{ type: 'riposte', label: '反击', target_id: 'enemy',
        cost: '反应 + 1枚d10优势骰（未命中也消耗）' }],
    }} />)
    fireEvent.click(screen.getByRole('button', { name: /反击.*反应/ }))
    expect(onReact).toHaveBeenCalledWith('riposte', 'enemy', 'hero', expect.objectContaining({ pending_reaction_id: 'riposte-1' }))
  })
  it('labels a retaliation spell defense as a save and forwards the saved choice', () => {
    const onReact = vi.fn(), onCancel = vi.fn()
    const prompt = { trigger: 'reaction_saving_throw', reactor_character_id: 'hero', target_id: 'hero',
      pending_reaction_id: 'rebuke-save', options: [{ type: 'bardic_reaction_save', label: '使用吟游激励', cost: '不消耗反应' }] }
    render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
    expect(screen.getByRole('dialog', { name: '法术豁免：吟游激励' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /使用吟游激励/ }))
    expect(onReact).toHaveBeenCalledWith('bardic_reaction_save', 'hero', 'hero', expect.objectContaining({ pending_reaction_id: 'rebuke-save' }))
    fireEvent.click(screen.getByRole('button', { name: '采用原结果' }))
    expect(onCancel).toHaveBeenCalledWith(prompt)
  })
  it.each([0, 15])('forwards the chosen push distance %i from the server prompt', distance => {
    const onReact = vi.fn()
    render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
      trigger: 'weapon_attack_roll', reactor_character_id: 'hero', pending_reaction_id: 'push', combat_id: 'battle',
      options: [0, 5, 10, 15].map(ft => ({ type: 'pushing_attack', target_id: 'enemy',
        maneuver_distance_ft: ft, label: `推离 ${ft}尺` })),
    }} />)
    fireEvent.click(screen.getByRole('button', { name: `推离 ${distance}尺` }))
    expect(onReact).toHaveBeenCalledWith('pushing_attack', 'enemy', 'hero', expect.objectContaining({
      maneuver_distance_ft: distance, pending_reaction_id: 'push', combat_id: 'battle',
    }))
  })
  it('shows a maneuver inspiration choice as a saving throw without spending a reaction', () => {
    const onReact = vi.fn(), onCancel = vi.fn()
    const prompt = { trigger: 'maneuver_saving_throw', reactor_character_id: 'hero', target_id: 'hero',
      pending_reaction_id: 'trip-save', options: [{ type: 'bardic_maneuver_save', label: '使用吟游激励', cost: '不消耗反应' }] }
    render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
    expect(screen.getByRole('dialog', { name: '战技豁免：吟游激励' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /使用吟游激励/ }))
    expect(onReact).toHaveBeenCalledWith('bardic_maneuver_save', 'hero', 'hero', expect.objectContaining({ pending_reaction_id: 'trip-save' }))
    fireEvent.click(screen.getByRole('button', { name: '采用原结果' }))
    expect(onCancel).toHaveBeenCalledWith(prompt)
  })
  it('keeps distinct sweeping target options and labels a friendly target', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
      trigger: 'weapon_attack_roll', target_id: 'primary', pending_reaction_id: 'sweep', reactor_character_id: 'hero',
      options: [{ type: 'sweeping_attack', label: '横扫攻击：敌人', target_id: 'second' },
        { type: 'sweeping_attack', label: '横扫攻击：同伴（友方）', target_id: 'ally' }],
    }} />)
    fireEvent.click(screen.getByRole('button', { name: '横扫攻击：同伴（友方）' }))
    expect(onReact).toHaveBeenCalledWith('sweeping_attack', 'ally', 'hero', expect.objectContaining({ pending_reaction_id: 'sweep' }))
  })
  it('presents Precision as a maneuver and keeps a failed choice recoverable', () => {
    const onReact = vi.fn(), onCancel = vi.fn()
    const prompt = { trigger: 'weapon_attack_roll', reactor_character_id: 'hero', target_id: 'enemy',
      pending_reaction_id: 'precision-1', options: [{ type: 'precision_attack', label: '精准攻击', cost: '消耗1枚优势骰；不消耗额外动作或反应' }] }
    const view = render(<ReactionPrompt currentCharacterId="hero" prompt={prompt} onReact={onReact} onCancel={onCancel} />)
    expect(screen.getByRole('dialog', { name: '攻击战技选择' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /精准攻击/ }))
    expect(onReact).toHaveBeenCalledWith('precision_attack', 'enemy', 'hero', expect.objectContaining({ pending_reaction_id: 'precision-1' }))
    fireEvent.click(screen.getByRole('button', { name: '不使用战技' }))
    expect(onCancel).toHaveBeenCalledWith(prompt)
    view.rerender(<ReactionPrompt currentCharacterId="hero" prompt={prompt} onReact={onReact} onCancel={onCancel} retryPending />)
    expect(screen.getByRole('button', { name: '不使用战技' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '重试上次战技' }))
    expect(onReact).toHaveBeenLastCalledWith()
  })
  it('keeps both Indomitable dice selectable and submits the selected original die', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} onCancel={vi.fn()}
      prompt={{ trigger: 'failed_saving_throw', reactor_character_id: 'hero', pending_reaction_id: 'save',
        combat_id: 'battle', options: [
          { type: 'indomitable', indomitable_die: 'used', label: '重掷采用的d20（8）' },
          { type: 'indomitable', indomitable_die: 'other', label: '重掷另一颗d20（2） · 建议' },
        ] }} />)
    fireEvent.click(screen.getByRole('button', { name: /重掷另一颗/ }))
    expect(onReact).toHaveBeenLastCalledWith('indomitable', null, 'hero', expect.objectContaining({
      indomitable_die: 'other', pending_reaction_id: 'save', combat_id: 'battle',
    }))
    fireEvent.click(screen.getByRole('button', { name: /重掷采用的/ }))
    expect(onReact).toHaveBeenLastCalledWith('indomitable', null, 'hero', expect.objectContaining({ indomitable_die: 'used' }))
  })

  it('labels Indomitable as a save choice and offers the original result', () => {
    const onCancel = vi.fn(), onReact = vi.fn()
    const prompt = { trigger: 'failed_saving_throw', reactor_character_id: 'hero', pending_reaction_id: 'save-1',
      combat_id: 'battle', context: '死亡豁免失败', options: [{ type: 'indomitable', label: '不屈：重掷豁免', cost: '不消耗反应' }] }
    render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
    expect(screen.getByRole('dialog', { name: '豁免失败：不屈' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /不屈：重掷豁免/ }))
    expect(onReact).toHaveBeenCalledWith('indomitable', null, 'hero', expect.objectContaining({ pending_reaction_id: 'save-1' }))
    fireEvent.click(screen.getByRole('button', { name: '采用原结果' }))
    expect(onCancel).toHaveBeenCalledWith(prompt)
  })
  it('retries an uncertain original choice even after the selected actor changed', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt prompt={{ reactor_character_id: 'hero' }} currentCharacterId="other"
      retryPending onReact={onReact} onCancel={vi.fn()} error="网络中断" />)
    expect(screen.getByRole('button', { name: '放弃反应' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '重试上次反应' }))
    expect(onReact).toHaveBeenCalledWith()
    expect(screen.getByRole('alert')).toHaveTextContent('网络中断')
  })

  it('maps backend available_reactions into clickable reaction actions', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming attack',
          attacker_id: 'enemy-1',
          reactor_character_id: 'char-2',
          available_reactions: [
            {
              id: 'hellish_rebuke',
              type: 'hellish_rebuke',
              name: 'Hellish Rebuke',
              effect: 'Deal fire damage',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Hellish Rebuke/ }))

    expect(onReact).toHaveBeenCalledWith('hellish_rebuke', 'enemy-1', 'char-2', expect.any(Object))
  })

  it('prefers reaction id when backend type is generic', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming spell',
          target_id: 'enemy-mage',
          reactor_character_id: 'char-2',
          available_reactions: [
            {
              id: 'counterspell',
              type: 'spell',
              name: 'Counterspell',
              effect: 'Cancel the spell',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Counterspell/ }))

    expect(onReact).toHaveBeenCalledWith('counterspell', 'enemy-mage', 'char-2', expect.any(Object))
  })

  it('targets the caster for restored spell-cast prompts without explicit target id', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          trigger: 'spell_cast',
          context: 'Incoming spell',
          caster_id: 'enemy-mage',
          reactor_character_id: 'char-2',
          available_reactions: [
            {
              id: 'counterspell',
              type: 'spell',
              name: 'Counterspell',
              effect: 'Cancel the spell',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Counterspell/ }))

    expect(onReact).toHaveBeenCalledWith('counterspell', 'enemy-mage', 'char-2', expect.any(Object))
  })

  it('fills option targets from the caster for compact restored spell-cast prompts', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          trigger: 'spell_cast',
          context: 'Incoming spell',
          caster_id: 'enemy-mage',
          reactor_character_id: 'char-2',
          available_reactions: [{ type: 'counterspell', name: 'Counterspell' }],
          options: [{ type: 'counterspell', label: 'Counterspell' }],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Counterspell/ }))

    expect(onReact).toHaveBeenCalledWith('counterspell', 'enemy-mage', 'char-2', expect.any(Object))
  })

  it('passes Absorb Elements actions through from available reactions', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming fire damage',
          attacker_id: 'enemy-1',
          reactor_character_id: 'char-2',
          available_reactions: [
            {
              id: 'absorb_elements',
              type: 'absorb_elements',
              name: 'Absorb Elements',
              effect: 'Reduce fire damage',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Absorb Elements/ }))

    expect(onReact).toHaveBeenCalledWith('absorb_elements', 'enemy-1', 'char-2', expect.any(Object))
  })

  it('passes Cutting Words die metadata through to the reaction handler', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming attack',
          attacker_id: 'enemy-1',
          reactor_character_id: 'char-2',
          available_reactions: [
            {
              id: 'cutting_words',
              type: 'cutting_words',
              name: 'Cutting Words',
              cost: 'reaction + Bardic Inspiration d8',
              die: 'd8',
              effect: 'Roll d8 and subtract it from the attack.',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cutting Words/ }))

    expect(onReact).toHaveBeenCalledWith(
      'cutting_words',
      'enemy-1',
      'char-2',
      expect.objectContaining({ die: 'd8' }),
    )
  })

  it('passes Cutting Words damage die metadata through to the reaction handler', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming damage',
          attacker_id: 'enemy-1',
          reactor_character_id: 'char-2',
          available_reactions: [
            {
              id: 'cutting_words_damage',
              type: 'cutting_words_damage',
              name: 'Cutting Words: Damage',
              cost: 'reaction + Bardic Inspiration d8',
              die: 'd8',
              effect: 'Roll d8 and subtract it from the damage roll.',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cutting Words: Damage/ }))

    expect(onReact).toHaveBeenCalledWith(
      'cutting_words_damage',
      'enemy-1',
      'char-2',
      expect.objectContaining({ die: 'd8' }),
    )
  })

  it('passes Bardic spell-save die metadata through to the reaction handler', async () => {
    const onReact = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          trigger: 'spell_save',
          caster_name: 'Host Cleric',
          spell_name: 'Sacred Flame',
          target_id: 'char-2',
          reactor_character_id: 'char-2',
          save_ability: 'dex',
          save_dc: 15,
          die: 'd8',
          available_reactions: [
            {
              id: 'bardic_spell_save',
              type: 'bardic_spell_save',
              name: 'Bardic Inspiration',
              cost: 'spend Bardic Inspiration d8',
              die: 'd8',
              effect: 'Roll d8 and add it to this saving throw.',
            },
          ],
        }}
        onReact={onReact}
        onCancel={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Bardic Inspiration/ }))

    expect(onReact).toHaveBeenCalledWith(
      'bardic_spell_save',
      'char-2',
      'char-2',
      expect.objectContaining({ die: 'd8' }),
    )
    expect(screen.getByText('DEX save DC15')).toBeInTheDocument()
    expect(screen.getByText('Bardic d8')).toBeInTheDocument()
  })

  it('passes the prompt back when cancelling a reaction window', async () => {
    const prompt = {
      trigger: 'spell_cast',
      context: 'Incoming spell',
      target_id: 'enemy-mage',
      reactor_character_id: 'char-2',
      available_reactions: [],
    }
    const onCancel = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={prompt}
        onReact={vi.fn()}
        onCancel={onCancel}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /放弃|鏀惧純/ }))

    expect(onCancel).toHaveBeenCalledWith(prompt)
  })

  it('explains when an eligible reactor has no usable reaction option', () => {
    const prompt = {
      trigger: 'incoming_attack',
      context: 'Incoming attack',
      attacker_id: 'enemy-1',
      reactor_character_id: 'char-2',
      available_reactions: [],
    }
    const onReact = vi.fn()
    const onCancel = vi.fn()

    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={prompt}
        onReact={onReact}
        onCancel={onCancel}
      />,
    )

    expect(screen.getByRole('dialog', { name: '反应触发' })).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: '反应触发' })).toHaveAttribute('aria-live', 'polite')
    expect(screen.getByText('没有可用反应')).toBeInTheDocument()
    expect(screen.getByText('等待你的裁定')).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '可用反应' })).toBeInTheDocument()
    expect(screen.getByText('当前没有可用反应，只能放弃反应窗口。')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Shield|Counterspell|Hellish Rebuke|Absorb Elements/ })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /放弃反应/ }))
    expect(onCancel).toHaveBeenCalledWith(prompt)
    expect(onReact).not.toHaveBeenCalled()
  })

  it('shows a non-blocking watcher notice for non-reactors', () => {
    const onReact = vi.fn()
    const onCancel = vi.fn()
    render(
      <ReactionPrompt
        currentCharacterId="host-char"
        prompt={{
          context: 'Incoming attack',
          attacker_id: 'enemy-1',
          reactor_character_id: 'guest-char',
          available_reactions: [
            {
              id: 'shield',
              type: 'shield',
              name: 'Shield',
              effect: '+5 AC',
            },
          ],
        }}
        onReact={onReact}
        onCancel={onCancel}
      />,
    )

    expect(screen.getByRole('status')).toHaveTextContent('guest-char 正在选择反应')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Shield/ })).not.toBeInTheDocument()
    expect(onReact).not.toHaveBeenCalled()
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('renders incoming attack details and reaction costs for the eligible reactor', () => {
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming attack',
          attacker_id: 'enemy-1',
          reactor_character_id: 'char-2',
          attack_roll: 18,
          player_ac: 14,
          incoming_damage: 9,
          target_hp_before_damage: 12,
          available_reactions: [
            {
              id: 'shield',
              type: 'shield',
              name: 'Shield',
              cost: '1st-level spell slot',
              effect: '+5 AC',
              damage_prevented: 9,
            },
          ],
        }}
        onReact={vi.fn()}
        onCancel={vi.fn()}
      />,
    )

    expect(screen.getByRole('dialog', { name: '反应触发' })).toBeInTheDocument()
    expect(screen.getByText('1 个可用反应')).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '可用反应' })).toBeInTheDocument()
    expect(screen.getByText('攻击 18 vs AC14')).toBeInTheDocument()
    expect(screen.getByText('伤害 9')).toBeInTheDocument()
    expect(screen.getByText('HP 12 -> 3')).toBeInTheDocument()
    expect(screen.getByText('结果预览')).toBeInTheDocument()
    expect(screen.getByText('不反应 HP 12 -> 3')).toBeInTheDocument()
    expect(screen.getByText('使用后 HP 12 -> 12')).toBeInTheDocument()
    expect(screen.getByText('减免 9 伤害')).toBeInTheDocument()
    const action = screen.getByRole('button', { name: /Shield/ })
    expect(action).toHaveAttribute(
      'title',
      'Shield - +5 AC · 1st-level spell slot · 不反应 HP 12 -> 3；使用后 HP 12 -> 12 · 减免 9 伤害',
    )
    expect(screen.getByText('1st-level spell slot')).toBeInTheDocument()
  })

  it('calls out when a reaction avoids dropping to zero hp', () => {
    render(
      <ReactionPrompt
        currentCharacterId="char-2"
        prompt={{
          context: 'Incoming attack',
          attacker_id: 'enemy-1',
          reactor_character_id: 'char-2',
          incoming_damage: 12,
          target_hp_before_damage: 8,
          available_reactions: [
            {
              id: 'absorb_elements',
              type: 'absorb_elements',
              name: 'Absorb Elements',
              damage_prevented: 7,
            },
          ],
        }}
        onReact={vi.fn()}
        onCancel={vi.fn()}
      />,
    )

    expect(screen.getByText('不反应 HP 8 -> 0')).toBeInTheDocument()
    expect(screen.getByText('使用后 HP 8 -> 3')).toBeInTheDocument()
    expect(screen.getByText('可避免倒地')).toBeInTheDocument()
  })
})


it('offers distinct Shield slot buttons and submits the chosen level', () => {
  const onReact = vi.fn()
  const available_reactions = [1, 4].map(level => ({ type: 'shield', name: `护盾术 · ${level}环`,
    spell_slot_level: level, cost: `反应 + ${level}环法术位`, effect: '+5 AC' }))
  render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
    reactor_character_id: 'hero', pending_reaction_id: 'shield-slots', combat_id: 'battle',
    attacker_id: 'enemy', available_reactions,
  }} />)
  expect(screen.getByText('反应 + 1环法术位')).toBeInTheDocument()
  expect(screen.getByText('反应 + 4环法术位')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /护盾术 · 4环/ }))
  expect(onReact).toHaveBeenCalledWith('shield', 'enemy', 'hero', expect.objectContaining({
    spell_slot_level: 4, pending_reaction_id: 'shield-slots', combat_id: 'battle',
  }))
})

it('shows paid ray damage while concentration waits and submits a save choice', () => {
  const onReact = vi.fn()
  render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
    reactor_character_id: 'hero', target_id: 'hero', pending_reaction_id: 'concentration-choice', combat_id: 'battle',
    trigger: 'failed_saving_throw', resolution_stage: 'before_save_effect',
    damage_applied: true, applied_damage: 5, ray_progress: { current: 2, total: 3 },
    context: '专注豁免失败（总值 9）。',
    options: [{ type: 'indomitable', label: '不屈：重掷豁免', cost: '不消耗动作或反应' }],
  }} />)
  expect(screen.getByText(/第 2\/3 束射线的 5 点伤害已结算/)).toHaveTextContent('重掷不会撤销这次伤害')
  expect(screen.getByText('不消耗动作或反应')).toBeInTheDocument()
  expect(screen.queryByText(/尚未扣血/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /不屈：重掷豁免/ }))
  expect(onReact).toHaveBeenCalledWith('indomitable', 'hero', 'hero', expect.objectContaining({
    pending_reaction_id: 'concentration-choice', combat_id: 'battle',
  }))
})

it('keeps plain, Precision and Lunging choices distinct for the same attack', () => {
  const onReact = vi.fn()
  render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{
    trigger: 'readied_attack', resolution_stage: 'before_attack', reactor_character_id: 'hero',
    pending_reaction_id: 'ready-launch', combat_id: 'battle', target_id: 'enemy',
    options: [
      { type: 'ready_attack', attack_maneuver: 'none', label: '发动准备攻击' },
      { type: 'ready_attack', attack_maneuver: 'precision', label: '准备攻击 · 预先精准', cost: '实际攻击时消耗1枚优势骰' },
      { type: 'ready_attack', attack_maneuver: 'lunging', label: '准备攻击 · 突刺', cost: '仅在自己的回合增加本次触及' },
    ],
  }} />)
  fireEvent.click(screen.getByRole('button', { name: /预先精准/ }))
  expect(onReact).toHaveBeenLastCalledWith('ready_attack', 'enemy', 'hero', expect.objectContaining({
    attack_maneuver: 'precision', pending_reaction_id: 'ready-launch', combat_id: 'battle',
  }))
  fireEvent.click(screen.getByRole('button', { name: '发动准备攻击' }))
  expect(onReact).toHaveBeenLastCalledWith('ready_attack', 'enemy', 'hero', expect.objectContaining({ attack_maneuver: 'none' }))
  fireEvent.click(screen.getByRole('button', { name: /突刺/ }))
  expect(onReact).toHaveBeenLastCalledWith('ready_attack', 'enemy', 'hero', expect.objectContaining({ attack_maneuver: 'lunging' }))
})

it.each(['live', 'available-only'])('keeps Magic Initiate Absorb Elements separate from a same-tier combat slot (%s)', format => {
  const onReact = vi.fn()
  const slot = { id: 'absorb_elements', type: 'absorb_elements', name: '吸收元素 · 1环',
    cost: '反应 + 1环法术位', spell_slot_level: 1 }
  const feat = { ...slot, id: 'absorb_elements_magic_initiate', name: '吸收元素 · 魔法学徒',
    cost: '反应 + 魔法学徒次数', absorb_elements_source: 'magic_initiate', resource_source: 'magic_initiate', uses_remaining: 1 }
  const subtle = option => ({ ...option, name: `精妙${option.name}`, cost: `${option.cost} + 1术法点`, metamagic: 'subtle' })
  const rows = [slot, feat, subtle(slot), subtle(feat)]
  const makePrompt = (available_reactions, omitFeatTier = false) => ({
    trigger: 'hazard_absorb', reactor_character_id: 'hero', target_id: 'hazard', pending_reaction_id: 'damage-absorb', combat_id: 'battle',
    available_reactions,
    ...(format === 'live' ? { options: available_reactions.map(option => ({
      type: option.type, label: option.name,
      spell_slot_level: omitFeatTier && option.absorb_elements_source ? undefined : option.spell_slot_level,
      absorb_elements_source: option.absorb_elements_source, metamagic: option.metamagic,
    })) } : {}),
  })
  const { rerender } = render(<ReactionPrompt prompt={makePrompt(rows)} currentCharacterId="hero" onReact={onReact} />)
  const buttonFor = option => screen.getByRole('button', { name: name => name.startsWith(option.name) })
  const buttons = rows.map(option => {
    const button = buttonFor(option)
    expect(button).toHaveTextContent(option.cost)
    return button
  })
  rerender(<ReactionPrompt prompt={makePrompt([...rows].reverse(), true)} currentCharacterId="hero" onReact={onReact} />)
  expect(onReact).not.toHaveBeenCalled()
  rows.forEach((option, index) => {
    const button = buttonFor(option)
    expect(button).toBe(buttons[index])
    expect(button).toHaveTextContent(option.cost)
    fireEvent.click(button)
    const [type, target, character, intent] = onReact.mock.calls[index]
    expect([type, target, character]).toEqual(['absorb_elements', 'hazard', 'hero'])
    expect(intent).toMatchObject({ pending_reaction_id: 'damage-absorb', combat_id: 'battle' })
    expect(intent.absorb_elements_source).toBe(option.absorb_elements_source)
    expect(intent.resource_source).toBe(option.resource_source)
    expect(intent.uses_remaining).toBe(option.uses_remaining)
    expect(intent.metamagic).toBe(option.metamagic)
  })
})

it.each(['live', 'available-only'])('shows independent same-ring Absorb Elements options and the saved damage choice (%s)', format => {
  const onReact = vi.fn()
  const option = (kind, prevented) => ({
    id: 'absorb_elements', type: 'absorb_elements', name: '吸收元素 · 3环',
    spell_slot_level: 3, absorb_elements_damage_type: kind, extra_damage_dice: '3d6',
    damage_prevented: prevented, reduced_damage: 20 - prevented,
  })
  const fire = option('fire', 4)
  const acid = option('acid', 6)
  const makePrompt = (available_reactions) => ({
    trigger: 'incoming_attack', reactor_character_id: 'hero', attacker_id: 'enemy',
    pending_reaction_id: 'mixed-hit', combat_id: 'battle', target_hp_before_damage: 30,
    damage_without_reaction: 20, available_reactions,
    ...(format === 'live' ? { options: available_reactions.map(row => ({
      type: row.type, label: row.name, spell_slot_level: row.spell_slot_level,
      absorb_elements_damage_type: row.absorb_elements_damage_type,
    })) } : {}),
  })
  const { rerender } = render(<ReactionPrompt prompt={makePrompt([fire, acid])} currentCharacterId="hero" onReact={onReact} />)
  const fireChoice = screen.getByRole('button', { name: /抵抗火焰/ })
  const acidChoice = screen.getByRole('button', { name: /抵抗强酸/ })
  expect(fireChoice).toHaveTextContent('减免 4 伤害')
  expect(acidChoice).toHaveTextContent('减免 6 伤害')
  expect(acidChoice).toHaveTextContent('下回合首次近战命中额外 3d6 强酸伤害')
  rerender(<ReactionPrompt prompt={makePrompt([acid, fire])} currentCharacterId="hero" onReact={onReact} />)
  expect(screen.getByRole('button', { name: /抵抗强酸/ })).toBe(acidChoice)
  fireEvent.click(acidChoice)
  expect(onReact).toHaveBeenCalledWith('absorb_elements', 'enemy', 'hero', expect.objectContaining({
    absorb_elements_damage_type: 'acid', spell_slot_level: 3, pending_reaction_id: 'mixed-hit',
  }))
})

it.each(['live', 'available-only'])('preserves ordinary, Subtle, and Magic Initiate Shield choices after option reordering (%s)', promptFormat => {
  const onReact = vi.fn()
  const available_reactions = [
    { id: 'shield', type: 'shield', name: '护盾术 · 1环', spell_slot_level: 1, cost: '反应 + 1环法术位' },
    { id: 'shield_magic_initiate', type: 'shield', name: '护盾术 · 魔法学徒',
      shield_source: 'magic_initiate', resource_source: 'magic_initiate', cost: '反应 + 魔法学徒次数（长休恢复）' },
    { id: 'shield_subtle', type: 'shield', name: '精妙护盾术 · 1环', spell_slot_level: 1,
      metamagic: 'subtle', cost: '反应 + 1环法术位 + 1术法点' },
    { id: 'shield_magic_initiate', type: 'shield', name: '精妙护盾术 · 魔法学徒', shield_source: 'magic_initiate',
      resource_source: 'magic_initiate', metamagic: 'subtle', cost: '反应 + 魔法学徒次数（长休恢复） + 1术法点' },
  ]
  const options = available_reactions.map(({ id, type, name, spell_slot_level, shield_source, metamagic }) => ({
    id, type, label: name, ...(spell_slot_level ? { spell_slot_level } : {}),
    ...(shield_source ? { shield_source } : {}), ...(metamagic ? { metamagic } : {}),
  }))
  const prompt = {
    reactor_character_id: 'hero', pending_reaction_id: 'shield-sources', combat_id: 'battle',
    attacker_id: 'enemy', available_reactions, ...(promptFormat === 'live' ? { options } : {}),
  }
  const { rerender } = render(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={prompt} />)
  const ordinary = screen.getByRole('button', { name: /^护盾术 · 1环/ })
  const subtle = screen.getByRole('button', { name: /^精妙护盾术 · 1环/ })
  const feat = screen.getByRole('button', { name: /^护盾术 · 魔法学徒/ })
  const subtleFeat = screen.getByRole('button', { name: /^精妙护盾术 · 魔法学徒/ })
  expect(ordinary).toHaveTextContent(available_reactions[0].cost)
  expect(feat).toHaveTextContent(available_reactions[1].cost)
  expect(subtle).toHaveTextContent(available_reactions[2].cost)
  expect(subtleFeat).toHaveTextContent(available_reactions[3].cost)
  rerender(<ReactionPrompt currentCharacterId="hero" onReact={onReact} prompt={{ ...prompt,
    available_reactions: [...available_reactions].reverse(), ...(promptFormat === 'live' ? { options: [...options].reverse() } : {}),
  }} />)
  expect(screen.getByRole('button', { name: /^护盾术 · 1环/ })).toBe(ordinary)
  expect(screen.getByRole('button', { name: /^精妙护盾术 · 1环/ })).toBe(subtle)
  expect(screen.getByRole('button', { name: /^护盾术 · 魔法学徒/ })).toBe(feat)
  expect(screen.getByRole('button', { name: /^精妙护盾术 · 魔法学徒/ })).toBe(subtleFeat)
  fireEvent.click(feat)
  expect(onReact).toHaveBeenCalledWith('shield', 'enemy', 'hero', expect.objectContaining({
    shield_source: 'magic_initiate', pending_reaction_id: 'shield-sources', combat_id: 'battle',
  }))
  expect(onReact.mock.calls[0][3]).not.toHaveProperty('spell_slot_level')
  fireEvent.click(ordinary)
  expect(onReact.mock.calls[1][3]).toMatchObject({ spell_slot_level: 1 })
  expect(onReact.mock.calls[1][3]).not.toHaveProperty('shield_source')
  expect(onReact.mock.calls[1][3]).not.toHaveProperty('metamagic')
  fireEvent.click(subtle)
  expect(onReact).toHaveBeenLastCalledWith('shield', 'enemy', 'hero', expect.objectContaining({
    metamagic: 'subtle', spell_slot_level: 1, pending_reaction_id: 'shield-sources', combat_id: 'battle',
  }))
  expect(onReact.mock.calls[2][3]).not.toHaveProperty('shield_source')
  fireEvent.click(subtleFeat)
  expect(onReact).toHaveBeenLastCalledWith('shield', 'enemy', 'hero', expect.objectContaining({
    metamagic: 'subtle', shield_source: 'magic_initiate', pending_reaction_id: 'shield-sources', combat_id: 'battle',
  }))
  expect(onReact.mock.calls[3][3]).not.toHaveProperty('spell_slot_level')
})

it('shows the saved lower-ring check and sends the original caster and paid check ID', () => {
  const onReact = vi.fn()
  const onCancel = vi.fn()
  const pending = { type: 'bardic_counterspell_check', trigger: 'bardic_counterspell_check',
    pending_reaction_id: 'paid-check', combat_id: 'battle', reactor_character_id: 'hero',
    caster_id: 'mage', check_roll: { d20: 9, rolls: [12, 9], total: 12 },
    options: [{ type: 'bardic_counterspell_check', label: '使用诗人激励 d6', cost: '消耗一个 d6 激励骰' }],
  }
  const prompt = getPendingReactionPrompt({ reaction_used: true, pending_spell_reaction: pending }, 'hero')
  render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={onReact} onCancel={onCancel} />)
  expect(screen.getByRole('dialog', { name: '反制检定：诗人激励' })).toHaveTextContent('d20 12、9，取 9 · 检定总值 12')
  fireEvent.click(screen.getByRole('button', { name: /使用诗人激励 d6/ }))
  expect(onReact).toHaveBeenCalledWith('bardic_counterspell_check', 'mage', 'hero',
    expect.objectContaining({ pending_reaction_id: 'paid-check', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '保留原检定' }))
  expect(onCancel).toHaveBeenCalledWith(prompt)
})

it('binds the Lore observer and checked caster and hides the choice from another character', () => {
  const onReact = vi.fn()
  const pending = { type: 'cutting_words_counterspell_check', trigger: 'cutting_words_counterspell_check',
    pending_reaction_id: 'lore-check', combat_id: 'battle', reactor_character_id: 'lore',
    caster_id: 'enemy', check_roll: { d20: 11, rolls: [11], total: 14 },
    options: [{ type: 'cutting_words_counterspell_check', label: '使用切割之语 d6' }],
  }
  const { rerender } = render(<ReactionPrompt prompt={pending} currentCharacterId="caster" onReact={onReact} />)
  expect(screen.getByRole('status')).toHaveTextContent('lore')
  expect(screen.queryByText('d20 11 · 检定总值 14')).toBeNull()
  rerender(<ReactionPrompt prompt={pending} currentCharacterId="lore" onReact={onReact} />)
  const dialog = screen.getByRole('dialog', { name: '反制检定：切割之语' })
  expect(dialog).toHaveTextContent('d20 11 · 检定总值 14')
  fireEvent.click(screen.getByRole('button', { name: /使用切割之语 d6/ }))
  expect(onReact).toHaveBeenCalledWith('cutting_words_counterspell_check', 'enemy', 'lore',
    expect.objectContaining({ pending_reaction_id: 'lore-check', combat_id: 'battle' }))
})
