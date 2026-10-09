import { describe, it, expect } from 'vitest'
import { buildCharacterCreateModel } from '../characterCreate'
import { creationStepIssues, recommendedStandardArray } from '../characterCreateGuidance'

describe('creation guidance', () => {
  it('identifies incomplete steps and keeps multiclass ability checks after the ability editor', () => {
    const form = { name: '', race: '', char_class: 'Fighter', level: 1, multiclassEnabled: true, multiclass_class: 'Wizard' }
    const input = { form, options: {}, scoreMethod: 'standard', standardAssigned: {}, chosenSkills: [], chosenCantrips: [], chosenSpells: [] }
    const issues = creationStepIssues({ ...input, model: buildCharacterCreateModel(input) })
    expect(issues[1]).toEqual(['填写英雄姓名', '选择种族'])
    expect(issues[2]).toContain('能力值尚未满足兼职条件')
    expect(issues[3][0]).toContain('当前 0 项')
  })
  it('offers complete distinct standard arrays for all twelve classes without filling identity', () => {
    for (const key of ['Fighter','Barbarian','Paladin','Ranger','Rogue','Monk','Wizard','Cleric','Druid','Bard','Sorcerer','Warlock']) {
      expect(Object.values(recommendedStandardArray(key)).sort()).toEqual([0,1,2,3,4,5])
    }
    expect(recommendedStandardArray('unknown')).toBeNull()
    expect(recommendedStandardArray('Wizard').int).toBe(0)
  })
})
