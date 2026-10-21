import { describe, expect, it } from 'vitest'
import { creationManeuverPlan } from '../battleMaster'
import { buildLevelUpManeuverChoicePlan } from '../levelUpSpellChoices'

const maneuvers = Object.fromEntries(Array.from({ length: 16 }, (_, i) => [`m${i}`, { name: `Maneuver ${i}` }]))
const options = { maneuvers }

describe('Battle Master learning plan', () => {
  it.each([[3, 3], [7, 5], [10, 7], [15, 9], [20, 9]])('limits level %s creation to %s learned choices', (level, count) => {
    const plan = creationManeuverPlan('Fighter', { level, subclass: 'Battle Master' }, options)
    expect(plan.choices).toHaveLength(16)
    expect(plan.selected).toHaveLength(count)
    expect(plan.valid).toBe(true)
    expect(creationManeuverPlan('Fighter', { level, subclass: 'Battle Master', maneuver_choices: [] }, options).valid).toBe(false)
  })
  it('prunes stale higher level selections and hides choices for another class', () => {
    const form = { level: 3, subclass: 'Battle Master', maneuver_choices: Object.keys(maneuvers) }
    expect(creationManeuverPlan('Fighter', form, options).selected).toHaveLength(3)
    expect(creationManeuverPlan('Wizard', form, options).selected).toEqual([])
  })
  it.each([3, 4, 6, 7, 9, 10, 14, 15])('only offers replacement at the next learning milestone from level %s', level => {
    const plan = buildLevelUpManeuverChoicePlan({ char_class: 'Fighter', level, subclass: 'Battle Master',
      class_resources: { maneuvers: ['m0', 'm1', 'm2'] } }, options)
    expect(plan.canReplace).toBe([6, 9, 14].includes(level))
    expect(plan.currentKnown).toEqual(['m0', 'm1', 'm2'])
    expect(plan.replacementKnownOptions.map(value => value.id)).toEqual(plan.currentKnown)
    expect(plan.maneuverOptions.map(value => value.id)).not.toContain('m0')
  })
})
