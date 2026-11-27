import { describe, expect, it } from 'vitest'
import {
  getReactionOptionHpPreview,
  getReactionOptionOutcome,
  getReactionPromptContext,
  getReactionPromptMeta,
  isReactionPromptForCharacter,
  normalizeReactionOptions,
  resolveReactionPromptTargetId,
  spellReactionOptionKey,
} from '../combatReactionPrompt'

it('does not invent resisted damage when an older empty prompt lacks the preview', () => {
  const text = getReactionPromptContext({ resolution_stage: 'before_damage', damage_basis: 'raw_v1', incoming_damage: 12 })
  expect(text).toContain('掷出 12 点伤害')
  expect(text).toContain('尚待抗性结算')
  expect(text).not.toContain('undefined')
})

it('explains replacement concentration without claiming the character left combat', () => {
  const text = getReactionPromptContext({ cancelled_action: 'concentration',
    cancellation_reason: 'concentration_replaced' })
  expect(text).toContain('不会结束当前专注')
  expect(text).toContain('不消耗不屈')
  expect(text).not.toContain('已离场')
})

it('describes the explicit Magic Missile trigger without an attack roll or AC comparison', () => {
  const prompt = { trigger: 'magic_missile', resolution_stage: 'before_hit_confirmation',
    is_attack: false, damage_source: 'magic_missile', attacker_name: '法师', incoming_damage: 0,
    target_hp_before_damage: 20, available_reactions: [{ type: 'shield', name: '护盾术',
      effect: '抵消本次魔法飞弹的全部伤害', damage_prevented: 0 }] }
  expect(getReactionPromptContext(prompt)).toContain('魔法飞弹以你为目标')
  expect(getReactionPromptContext(prompt)).not.toMatch(/攻击|AC|0 点/)
  expect(getReactionPromptMeta(prompt)).toEqual(['魔法飞弹 · 无攻击检定', '尚未掷伤害骰'])
  expect(normalizeReactionOptions(prompt)[0].hp_preview).toBeUndefined()
})

it('describes hit confirmation without inventing zero damage or HP predictions', () => {
  const prompt = { resolution_stage: 'before_hit_confirmation', attacker_name: 'Knight',
    attack_roll: 17, player_ac: 14, incoming_damage: 0, damage_without_reaction: 0,
    target_hp_before_damage: 30, damage_basis: 'raw_v1' }
  expect(getReactionPromptContext(prompt)).toContain('尚未掷伤害骰')
  expect(getReactionPromptContext(prompt)).not.toContain('0 点')
  expect(getReactionPromptMeta(prompt)).toEqual(['攻击 17 vs AC14', '尚未掷伤害骰'])
  expect(getReactionOptionOutcome(prompt, { damage_prevented: 6 })).toBe(null)
})

it('describes the current ray using server damage and keeps its unspent HP preview', () => {
  const prompt = { damage_source: 'spell', spell_name: '灼热射线', ray_progress: { current: 2, total: 3 },
    resolution_stage: 'before_damage', attacker_name: 'Mage', incoming_damage: 11,
    damage_without_reaction: 11, target_hp_before_damage: 20, damage_basis: 'raw_v1',
    options: [{ type: 'absorb_elements', name: '吸收元素', damage_after_reaction: 5, damage_prevented: 6 }] }
  expect(getReactionPromptContext(prompt)).toContain('灼热射线第 2/3 束已命中')
  expect(getReactionPromptContext(prompt)).toContain('尚未扣血')
  expect(normalizeReactionOptions(prompt)[0].hp_outcome.hp_after_reaction).toBe(15)
})

it('uses server resistance settlement for raw-damage HP previews', () => {
  const prompt = { resolution_stage: 'before_damage', damage_basis: 'raw_v1',
    incoming_damage: 12, damage_without_reaction: 6, target_hp_before_damage: 5,
    target_temporary_hp_before_damage: 1,
    available_reactions: [{ type: 'uncanny_dodge', name: '灵巧闪避', damage_prevented: 3, damage_after_reaction: 3 }],
    options: [{ type: 'uncanny_dodge', label: '灵巧闪避' }] }
  const option = normalizeReactionOptions(prompt)[0]
  expect(option.hp_outcome.hp_without_reaction).toBe(0)
  expect(option.hp_outcome.hp_after_reaction).toBe(3)
  expect(getReactionPromptContext(prompt)).toContain('抗性结算后为 6 点')
})

describe('combatReactionPrompt', () => {
  it.each([['armor_of_agathys', '寒冰护甲反伤'], ['hellish_rebuke', '地狱斥责']])('names the real after-damage source %s', (damage_source, label) => {
    const prompt = { resolution_stage: 'after_damage', is_attack: false, damage_source,
      attacker_name: 'Mage', incoming_damage: 4, attack_roll: 0, player_ac: 15 }
    expect(getReactionPromptContext(prompt)).toBe(`Mage 的${label}已造成 4 点伤害，可选择受伤后的反应`)
    expect(getReactionPromptMeta(prompt)).toEqual(['伤害 4'])
    expect(getReactionOptionOutcome(prompt, { damage_prevented: 4 })).toBeNull()
  })
  it('accounts for temporary HP before predicting a prevented knockout', () => {
    const result = getReactionOptionOutcome({ target_hp_before_damage: 4,
      target_temporary_hp_before_damage: 3, incoming_damage: 9 }, { damage_prevented: 4 })
    expect(result.hp_without_reaction).toBe(0)
    expect(result.hp_after_reaction).toBe(2)
  })

  it('describes post-damage reactions without promising to undo that damage', () => {
    const prompt = { resolution_stage: 'after_damage', attacker_name: 'Goblin',
      incoming_damage: 4, target_hp_before_damage: 8, target_hp_after_damage: 7 }
    expect(getReactionPromptContext(prompt)).toBe('Goblin 的攻击已造成 4 点伤害，可选择受伤后的反应')
    expect(getReactionOptionOutcome(prompt, { damage_prevented: 4 })).toBeNull()
    expect(getReactionPromptMeta(prompt)).toContain('HP 8 -> 7')
  })

  it('identifies whether a prompt belongs to the controlled character', () => {
    expect(isReactionPromptForCharacter({ reactor_character_id: 'char-1' }, 'char-1')).toBe(true)
    expect(isReactionPromptForCharacter({ reactor_character_id: 'char-1' }, 'char-2')).toBe(false)
    expect(isReactionPromptForCharacter({ reactor_character_id: 'char-1' }, null)).toBe(true)
    expect(isReactionPromptForCharacter({ context: 'legacy prompt' }, 'char-2')).toBe(true)
  })

  it('normalizes backend reaction options and fills target/reactor ids', () => {
    expect(normalizeReactionOptions({
      attacker_id: 'enemy-1',
      reactor_character_id: 'char-1',
      available_reactions: [
        {
          id: 'absorb_elements',
          type: 'absorb_elements',
          name: 'Absorb Elements',
          cost: '1st slot',
          effect: 'Reduce fire damage',
          damage_prevented: 4,
        },
      ],
    })).toEqual([
      {
        type: 'absorb_elements',
        target_id: 'enemy-1',
        character_id: 'char-1',
        label: 'Absorb Elements - Reduce fire damage',
        cost: '1st slot',
        damage_prevented: 4,
        hp_preview: '预计减免 4 伤害',
        hp_outcome: {
          prevented: 4,
          prevented_label: '减免 4 伤害',
          hp_preview: '预计减免 4 伤害',
        },
      },
    ])
  })

  it('uses caster id as the target for spell-cast reaction prompts', () => {
    const prompt = {
      trigger: 'spell_cast',
      caster_id: 'enemy-mage',
      reactor_character_id: 'char-1',
      available_reactions: [
        {
          id: 'counterspell',
          type: 'spell',
          name: 'Counterspell',
          effect: 'Cancel the spell',
        },
      ],
    }

    expect(resolveReactionPromptTargetId(prompt)).toBe('enemy-mage')
    expect(normalizeReactionOptions(prompt)).toEqual([
      expect.objectContaining({
        type: 'counterspell',
        target_id: 'enemy-mage',
        character_id: 'char-1',
        label: 'Counterspell - Cancel the spell',
      }),
    ])
  })

  it('keeps cost and identity separate for same-slot Counterspell variants', () => {
    const ordinary = { type: 'counterspell', spell_slot_level: 3, name: '反制法术（3环）', cost: '反应 + 3环法术位' }
    const subtle = { ...ordinary, metamagic: 'subtle', name: '精妙反制法术（3环）', cost: '反应 + 3环法术位 + 1点术法点' }
    const base = { trigger: 'spell_cast', caster_id: 'mage', reactor_character_id: 'hero', available_reactions: [ordinary, subtle] }
    const [normal, enhanced] = normalizeReactionOptions(base)
    expect(normal).not.toHaveProperty('metamagic')
    expect(enhanced.metamagic).toBe('subtle')
    expect(spellReactionOptionKey(normal)).not.toBe(spellReactionOptionKey(enhanced))
    const options = [{ type: 'counterspell', spell_slot_level: 3, metamagic: 'subtle' },
      { type: 'counterspell', spell_slot_level: 3, metamagic: null }]
    expect(normalizeReactionOptions({ ...base, options }).map(option => option.cost)).toEqual([subtle.cost, ordinary.cost])
  })

  it('previews reaction damage prevention as before and after hp', () => {
    expect(getReactionOptionHpPreview({
      target_hp_before_damage: 12,
      incoming_damage: 9,
    }, {
      damage_prevented: 4,
    })).toBe('不反应 HP 12 -> 3；使用后 HP 12 -> 7')
  })

  it('builds structured reaction outcome previews including downed risk', () => {
    expect(getReactionOptionOutcome({
      target_hp_before_damage: 8,
      incoming_damage: 12,
    }, {
      damage_prevented: 7,
    })).toEqual({
      prevented: 7,
      prevented_label: '减免 7 伤害',
      hp_before: 8,
      incoming_damage: 12,
      hp_without_reaction: 0,
      hp_after_reaction: 3,
      no_reaction_label: '不反应 HP 8 -> 0',
      reaction_label: '使用后 HP 8 -> 3',
      risk_label: '可避免倒地',
      hp_preview: '不反应 HP 8 -> 0；使用后 HP 8 -> 3',
    })
  })

  it('merges compact prompt options with rich available reaction details', () => {
    expect(normalizeReactionOptions({
      attacker_id: 'enemy-1',
      reactor_character_id: 'char-1',
      target_hp_before_damage: 12,
      incoming_damage: 9,
      available_reactions: [
        {
          id: 'shield',
          type: 'shield',
          name: 'Shield',
          cost: '1st-level spell slot',
          damage_prevented: 9,
        },
      ],
      options: [
        {
          type: 'shield',
          target_id: 'enemy-1',
          character_id: 'char-1',
          label: 'Shield - +5 AC',
        },
      ],
    })).toEqual([
      {
        type: 'shield',
        target_id: 'enemy-1',
        character_id: 'char-1',
        label: 'Shield - +5 AC',
        cost: '1st-level spell slot',
        damage_prevented: 9,
        hp_preview: '不反应 HP 12 -> 3；使用后 HP 12 -> 12',
        hp_outcome: {
          prevented: 9,
          prevented_label: '减免 9 伤害',
          hp_before: 12,
          incoming_damage: 9,
          hp_without_reaction: 3,
          hp_after_reaction: 12,
          no_reaction_label: '不反应 HP 12 -> 3',
          reaction_label: '使用后 HP 12 -> 12',
          risk_label: '',
          hp_preview: '不反应 HP 12 -> 3；使用后 HP 12 -> 12',
        },
      },
    ])
  })

  it('summarizes prompt context and combat math', () => {
    expect(getReactionPromptContext({
      attacker_name: 'Cult Mage',
      spell_name: 'Hold Person',
      trigger: 'spell_cast',
    })).toBe('Cult Mage 正在施放 Hold Person')

    expect(getReactionPromptMeta({
      attack_roll: 19,
      player_ac: 15,
      incoming_damage: 11,
      target_hp_before_damage: 14,
      spell_name: 'Fireball',
      spell_level: 3,
    })).toEqual([
      '攻击 19 vs AC15',
      '伤害 11',
      'HP 14 -> 3',
      'Fireball 3环',
    ])
  })
})


it('keeps same-spell slot choices paired with their own resource costs', () => {
  const available_reactions = [1, 4].map(level => ({ type: 'shield', id: 'shield', name: `护盾术 · ${level}环`,
    spell_slot_level: level, cost: `${level}环法术位`, damage_prevented: 5 }))
  const options = [1, 4].map(level => ({ type: 'shield', spell_slot_level: level, label: `护盾术 · ${level}环` }))
  const normalized = normalizeReactionOptions({ available_reactions, options })
  expect(normalized.map(option => [option.spell_slot_level, option.cost])).toEqual([[1, '1环法术位'], [4, '4环法术位']])
  expect(normalizeReactionOptions({ available_reactions }).map(option => option.spell_slot_level)).toEqual([1, 4])
  expect(normalizeReactionOptions({ available_reactions, options: [{ type: 'shield' }] })[0].cost).toBe('1环法术位')
})

it('distinguishes racial and learned Rebuke at the same spell level', () => {
  const available_reactions = [
    { type: 'hellish_rebuke', spell_slot_level: 2, name: '法术位二环', cost: '二环法术位' },
    { type: 'hellish_rebuke', spell_slot_level: 2, rebuke_source: 'infernal_legacy', name: '地狱传承', cost: '种族次数' },
  ]
  const options = available_reactions.map(({ type, spell_slot_level, rebuke_source }) => ({ type, spell_slot_level, ...(rebuke_source ? { rebuke_source } : {}) }))
  expect(normalizeReactionOptions({ available_reactions, options }).map(x => x.cost)).toEqual(['二环法术位', '种族次数'])
  expect(normalizeReactionOptions({ available_reactions })[1]).toMatchObject({ rebuke_source: 'infernal_legacy', cost: '种族次数' })
})
