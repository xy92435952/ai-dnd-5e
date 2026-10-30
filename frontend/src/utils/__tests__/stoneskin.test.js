import { describe, expect, it } from 'vitest'
import { buildConditionSummaries, formatConditionWithDuration } from '../conditionRules'
import { getSpellCastDisabledReason, applyActionResultEntityStates } from '../combat'

describe('Stoneskin internal effect presentation', () => {
  it('shows its exact defense scope and concentration as a beneficial effect', () => {
    const [state] = buildConditionSummaries(['stoneskin'], { stoneskin: { duration_rounds: 600 } })
    expect(state.label).toBe('石皮术')
    expect(state.tone).toBe('buff')
    expect(state.summary).toContain('非魔法钝击、穿刺和斩击')
    expect(state.summary).toContain('专注')
    expect(state.title).toContain('1 小时')
  })
  it.each([[600, '1 小时'], [599, '约 60 分钟'], [9, '9 轮']])('formats %s remaining rounds', (rounds, text) => {
    expect(formatConditionWithDuration('stoneskin', { stoneskin: { duration_rounds: rounds } })).toContain(text)
  })
  it('keeps the default catalog gate visible', () => {
    const spell = { name: '石皮', name_en: 'Stoneskin', type: 'utility', level: 4,
      support: { status: 'unsupported', combat_mode: 'unavailable', summary: '内部验收，暂不开放施放。' } }
    expect(getSpellCastDisabledReason({ spell, level: 4, available: () => 1, playerId: 'mage', selectedTarget: 'mage' })).toContain('内部验收')
  })
  it('updates both effect creation and removal without retaining stale duration', () => {
    const before = { entities: { ally: { conditions: [], condition_durations: {} } } }
    const cast = applyActionResultEntityStates(before, { target_state: { target_id: 'ally',
      conditions: ['stoneskin'], condition_durations: { stoneskin: { duration_rounds: 600 } } } })
    const ended = applyActionResultEntityStates(cast, { target_state: { target_id: 'ally', conditions: [], condition_durations: {} } })
    expect(cast.entities.ally.conditions).toEqual(['stoneskin'])
    expect(ended.entities.ally.conditions).toEqual([])
    expect(ended.entities.ally.condition_durations).toEqual({})
    expect(before.entities.ally.conditions).toEqual([])
  })
})
