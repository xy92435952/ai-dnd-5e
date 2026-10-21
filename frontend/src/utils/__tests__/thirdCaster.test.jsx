import { describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import { thirdCasterPlan, unrestrictedSelection } from '../thirdCaster'
import { buildCharacterCreateModel } from '../characterCreate'
import { buildLevelUpSpellChoicePlan } from '../levelUpSpellChoices'
import ThirdCasterSpellChoices from '../../components/ThirdCasterSpellChoices'

const rules = { subclass: 'Eldritch Knight', schools: ['防护', '塑能'], spell_list_class: 'Wizard',
  known_by_level: { 3: 3, 4: 4, 7: 5, 8: 6, 10: 7 }, cantrips_by_level: { 3: 2, 10: 3 },
  slots_by_level: { 3: { '1st': 2 }, 7: { '1st': 4, '2nd': 2 } }, unrestricted_levels: [3, 8, 14, 20] }
const details = [
  { name: '飞弹', level: 1, school: '塑能' }, { name: '护盾', level: 1, school: '防护' },
  { name: '护甲', level: 1, school: '防护' }, { name: '睡眠', level: 1, school: '惑控' },
  { name: '侦测', level: 1, school: '预言' }, { name: '碎裂', level: 2, school: '塑能' },
  { name: '火球', level: 3, school: '塑能' },
]
const options = { third_caster_rules: { Fighter: rules }, class_spell_details: { Wizard: details },
  class_cantrips: { Wizard: ['火焰射线', '法师之手', '光亮术'] }, spellcaster_classes: ['Wizard'] }
const knight = { char_class: 'Fighter', subclass: 'Eldritch Knight', level: 3,
  known_spells: ['飞弹', '护盾', '睡眠'], cantrips: ['火焰射线', '法师之手'],
  class_resources: { third_caster_unrestricted_spells: ['睡眠'] } }

describe('third caster choices', () => {
  it('unlocks only the actual subclass at level three and uses the slower slot progression', () => {
    expect(thirdCasterPlan(options, 'Fighter', 'Eldritch Knight', 2)).toBeNull()
    expect(thirdCasterPlan(options, 'Fighter', 'Champion', 3)).toBeNull()
    expect(thirdCasterPlan(options, 'Fighter', 'Eldritch Knight', 3)).toMatchObject({ knownCount: 3, cantripCount: 2, maxSpellLevel: 1 })
    expect(thirdCasterPlan(options, 'Fighter', 'Eldritch Knight', 7)).toMatchObject({ knownCount: 5, cantripCount: 2, maxSpellLevel: 2 })
  })

  it('validates creation counts, schools and explicit free slots', () => {
    const args = { form: { char_class: 'Fighter', subclass: 'Eldritch Knight', level: 3 }, options,
      scoreMethod: 'pointbuy', scores: {}, chosenSkills: [], chosenFeats: [],
      chosenCantrips: knight.cantrips, chosenSpells: knight.known_spells }
    expect(buildCharacterCreateModel(args)).toMatchObject({ isSpellcaster: true, cantripCount: 2,
      spellCount: 3, step4Valid: true, unrestrictedSpells: ['睡眠'] })
    expect(buildCharacterCreateModel({ ...args, chosenSpells: ['飞弹', '侦测', '睡眠'] }))
      .toMatchObject({ step4Valid: false, spellSelectionError: expect.stringContaining('最多 1') })
    expect(unrestrictedSelection({ ...rules, unrestrictedCount: 1 }, ['飞弹', '护盾', '护甲'], details, ['护盾']))
      .toEqual({ names: ['护盾'], error: '' })
  })

  it('requires the first spell choices when entering the subclass and restricts later learning', () => {
    const start = buildLevelUpSpellChoicePlan({ char_class: 'Fighter', subclass: 'Eldritch Knight', level: 2 }, options)
    expect(start).toMatchObject({ spellCapacity: 3, cantripCapacity: 2, preparationType: 'known', maxSpellLevel: 1 })
    expect(start.spellOptions).toEqual(['飞弹', '护盾', '护甲', '睡眠', '侦测'])
    const next = buildLevelUpSpellChoicePlan(knight, options, { replacementOld: '护盾' })
    expect(next.spellOptions).toEqual(['护甲'])
    expect(next.replacementNewOptions).toEqual(['护甲'])
    expect(next.thirdCaster.unrestrictedCount).toBe(0)
    const freeReplacement = buildLevelUpSpellChoicePlan(knight, options, { replacementOld: '睡眠' })
    expect(freeReplacement.replacementNewOptions).toEqual(['护甲', '侦测'])
    const eighth = buildLevelUpSpellChoicePlan({ ...knight, level: 7 }, options)
    expect(eighth.thirdCaster.unrestrictedCount).toBe(1)
    expect(eighth.spellOptions).toContain('侦测')
    expect(eighth.spellOptions).toContain('碎裂')
    expect(eighth.spellOptions).not.toContain('火球')
  })

  it('shows a visible preset and lets the player choose which restricted spell holds the free slot', () => {
    const changed = vi.fn()
    render(<ThirdCasterSpellChoices plan={{ ...rules, unrestrictedCount: 1 }}
      spells={['飞弹', '护盾', '护甲']} details={details} onChange={changed} />)
    expect(screen.getByLabelText('不限学派名额 1').value).toBe('飞弹')
    fireEvent.change(screen.getByLabelText('不限学派名额 1'), { target: { value: '护盾' } })
    expect(changed).toHaveBeenCalledWith(['护盾'])
    cleanup()
    render(<ThirdCasterSpellChoices plan={{ ...rules, unrestrictedCount: 1 }}
      spells={['飞弹', '睡眠', '侦测']} details={details} onChange={changed} />)
    expect(screen.getByRole('alert').textContent).toContain('最多 1')
  })
})
