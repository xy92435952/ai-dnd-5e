import { describe, expect, it } from 'vitest'
import { getSpellCastDisabledReason, applyActionResultEntityStates } from '../combat'
import { buildConditionSummaries } from '../conditionRules'

const spell = { name: '魔法护甲', name_en: 'Mage Armor', type: 'utility', level: 1,
  target_type: 'ally', requires_target: true }
const params = { spell, level: 1, available: () => 2, playerId: 'mage', selectedTarget: 'ally' }

describe('Mage Armor controls and live results', () => {
  it('asks for an explicit target and rejects enemies', () => {
    expect(getSpellCastDisabledReason({ ...params, selectedTarget: null })).toContain('选择一个目标')
    expect(getSpellCastDisabledReason({ ...params, combat: { entities: { ally: { is_enemy: true, hp_current: 10 } } } })).toContain('队友')
  })
  it('distinguishes equipped armor from carried armor and shields', () => {
    const entity = { hp_current: 10, equipment: { armor: [{ name: 'Leather', equipped: false }], shield: { equipped: true } } }
    expect(getSpellCastDisabledReason({ ...params, combat: { entities: { ally: entity } } })).toBe('')
    entity.equipment.armor[0].equipped = true
    expect(getSpellCastDisabledReason({ ...params, combat: { entities: { ally: entity } } })).toContain('正在穿戴护甲')
  })
  it('allows merged equipment in a beast form', () => {
    const entity = { hp_current: 10, equipment: { armor: [{ name: 'Leather', equipped: true }] }, class_resources: { wild_shape_active: 'Black Bear' } }
    expect(getSpellCastDisabledReason({ ...params, combat: { entities: { ally: entity } } })).toBe('')
  })
  it('shows the base formula and a beneficial status', () => {
    const [status] = buildConditionSummaries(['mage_armor'], { mage_armor: { duration_rounds: 4800 } })
    expect(status.label).toBe('魔法护甲')
    expect(status.tone).toBe('buff')
    expect(status.summary).toContain('13＋敏捷')
    expect(status.summary).toContain('穿甲时结束')
  })
  it('updates AC immediately without discarding other derived values or mutating the previous snapshot', () => {
    const original = { entities: { ally: { ac: 13, derived: { ac: 13, hp_max: 25 }, conditions: [] } } }
    const updated = applyActionResultEntityStates(original, { target_state: {
      target_id: 'ally', ac: 16, derived: { ac: 16 }, conditions: ['mage_armor'],
    } })
    expect(updated.entities.ally.derived).toEqual({ ac: 16, hp_max: 25 })
    expect(updated.entities.ally.ac).toBe(16)
    expect(original.entities.ally.ac).toBe(13)
  })
})
