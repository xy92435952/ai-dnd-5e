import { describe, expect, it } from 'vitest'
import { buildSpellRuleBadges, buildSpellRulePreview } from '../spellRuleBadges'

describe('buildSpellRuleBadges', () => {
  it('previews Magic Missile shared damage without rewriting the legacy catalog formula', () => {
    const spell = Object.freeze({ name: '魔法飞弹', name_en: 'Magic Missile', level: 1,
      type: 'damage', damage_dice: '3d4+3', upcast_dice: '1d4+1' })
    const badges = buildSpellRuleBadges(spell)
    expect(badges).toContainEqual({ key: 'resolve', label: '自动命中' })
    expect(badges).not.toContainEqual({ key: 'attack', label: '法术攻击' })
    expect(buildSpellRulePreview(spell, { caster: { derived: { spell_attack_bonus: 7 } } })).toEqual([
      { key: 'effect', label: '效果', value: '每枚伤害 1d4+1 · 全部飞弹共用一次伤害骰' },
      { key: 'resolve', label: '结算', value: '自动命中 · 无需攻击检定或豁免' },
    ])
    expect(spell.damage_dice).toBe('3d4+3')
  })

  it.each([[4, '1d8'], [5, '2d8'], [10, '2d8'], [11, '3d8'], [16, '3d8'], [17, '4d8'], [20, '4d8']])(
    'previews damage from character level %s', (level, expected) => {
      const spell = { level: 0, type: 'damage', damage_dice: '1d8',
        cantrip_scale: { 1: '1d8', 5: '2d8', 11: '3d8', 17: '4d8' } }
      expect(buildSpellRulePreview(spell, { caster: { level, derived: { caster_level: 1 } } })[0])
        .toEqual({ key: 'effect', label: '效果', value: `伤害 ${expected}` })
    })
  it('explains the current single beam limit without presenting combined beam damage', () => {
    expect(buildSpellRulePreview({ level: 0, type: 'damage', damage_dice: '1d10',
      cantrip_scaling: 'beams', beam_count_scale: { 1: 1, 5: 2, 11: 3, 17: 4 } }, { caster: { level: 20 } })[0].value)
      .toBe('伤害 1d10／束（当前仅一束）')
  })
  it('summarizes aoe save concentration spells', () => {
    expect(buildSpellRuleBadges({
      name: 'Entangle',
      level: 1,
      type: 'control',
      aoe: true,
      target_type: 'ground point',
      save: 'str',
      concentration: true,
    })).toEqual([
      { key: 'level', label: '1环' },
      { key: 'type', label: '控制' },
      { key: 'aoe', label: '范围' },
      { key: 'target', label: '地点' },
      { key: 'save', label: '力量豁免' },
      { key: 'concentration', label: '专注' },
    ])
  })

  it('marks cantrip attack roll spells', () => {
    expect(buildSpellRuleBadges({
      name: 'Fire Bolt',
      level: 0,
      type: 'damage',
      target_type: 'enemy',
      desc: 'Make a ranged spell attack.',
    }, { isCantrip: true })).toContainEqual({ key: 'attack', label: '法术攻击' })
  })

  it('previews spell effect, resolution, and timing before selection', () => {
    expect(buildSpellRulePreview({
      name: 'Fireball',
      level: 3,
      type: 'damage',
      damage: '8d6',
      save: 'dex',
      half_on_save: true,
      casting_time: '1 action',
      range: '150 ft',
    })).toEqual([
      { key: 'effect', label: '效果', value: '伤害 8d6' },
      { key: 'resolve', label: '结算', value: '敏捷豁免 · 成功减半' },
      { key: 'timing', label: '时机', value: '1 动作 · 射程 150 ft' },
    ])
  })

  it('includes caster DC and spell attack bonus when available', () => {
    expect(buildSpellRulePreview({
      name: 'Hold Person',
      level: 2,
      type: 'control',
      save: 'wis',
      casting_time: '1 action',
    }, {
      caster: { derived: { spell_save_dc: 15 } },
    })).toContainEqual({ key: 'resolve', label: '结算', value: '感知豁免 · DC 15' })

    expect(buildSpellRulePreview({
      name: 'Guiding Bolt',
      level: 1,
      type: 'damage',
      desc: 'Make a ranged spell attack.',
    }, {
      caster: { derived: { spell_attack_bonus: 6 } },
    })).toContainEqual({ key: 'resolve', label: '结算', value: '法术攻击检定 · +6' })
  })
})
