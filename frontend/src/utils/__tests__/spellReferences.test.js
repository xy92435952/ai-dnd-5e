import { describe, expect, it } from 'vitest'
import { createSpellReferences } from '../spellReferences'
import { buildLevelUpSpellChoicePlan } from '../levelUpSpellChoices'
import { getPlayerAvailableSpells, getPlayerSpellIssues, getMagicInitiateSpellCastInfo, spellNameMatches } from '../combat'

const id = slug => `5e_2014:spell:${slug}`
function entry(name, english, slug, level, school, aliases = []) {
  return { name, name_en: english, level, school, classes: ['Wizard'], identity: {
    spell_id: id(slug), canonical_name: english, aliases, rules_version: '5e_2014', books: ['PHB2014'],
  } }
}
const spells = [
  entry('守护屏障', 'Shield', 'shield', 1, '防护', ['护盾']),
  entry('魔法飞弹', 'Magic Missile', 'magic-missile', 1, '塑能'),
  entry('灼热之手', 'Burning Hands', 'burning-hands', 1, '塑能'),
  entry('魔法护甲', 'Mage Armor', 'mage-armor', 1, '防护'),
  entry('睡眠', 'Sleep', 'sleep', 1, '惑控'),
  entry('火焰射线', 'Fire Bolt', 'fire-bolt', 0, '塑能'),
  entry('法师之手', 'Mage Hand', 'mage-hand', 0, '咒法'),
  entry('光亮术', 'Light', 'light', 0, '塑能'),
]
const rules = { subclass: 'Eldritch Knight', schools: ['防护', '塑能'], spell_list_class: 'Wizard',
  known_by_level: { 3: 3, 4: 4 }, cantrips_by_level: { 3: 2 }, slots_by_level: { 3: { '1st': 2 } },
  unrestricted_levels: [3, 8, 14, 20] }
const options = { third_caster_rules: { Fighter: rules }, class_spell_details: { Wizard: spells },
  class_cantrips: { Wizard: ['火焰射线', '法师之手', '光亮术'] },
  spell_source_catalog: Object.fromEntries(spells.map(spell => [spell.name, spell.identity])) }
const actor = { level: 3, char_class: 'Fighter', subclass: 'Eldritch Knight',
  known_spells: ['Magic Missile', '护盾', 'Burning Hands'], cantrips: [id('fire-bolt'), 'Mage Hand'],
  class_resources: { third_caster_unrestricted_spells: ['护盾'] } }

describe('saved spell references in player choices', () => {
  it('finds current names from frozen labels, official names, IDs and saved custom bindings', () => {
    const record = { version: 1, bindings: { '旧屏障': id('shield') } }
    const before = structuredClone({ spells, record })
    const refs = createSpellReferences({ spells, record })
    for (const name of ['护盾', 'Shield', '  shield ', id('shield'), '旧屏障']) expect(refs.canonical(name)).toBe('守护屏障')
    expect(refs.resolve('ShieId')).toBeNull()
    expect(refs.resolve(id('find-familiar'))).toBeNull()
    expect({ spells, record }).toEqual(before)
  })

  it('excludes learned aliases from new choices and preserves the original free slot', () => {
    const before = structuredClone(actor)
    const plan = buildLevelUpSpellChoicePlan(actor, options, { replacementOld: '护盾' })
    expect(plan.spellOptions).toEqual(['魔法护甲'])
    expect(plan.replacementNewOptions).toEqual(['魔法护甲', '睡眠'])
    expect(plan.replacementKnownOptions).toEqual(actor.known_spells)
    expect(plan.replacementLabels['护盾']).toBe('守护屏障')
    expect(plan.identityError).toBe('')
    const restricted = buildLevelUpSpellChoicePlan(actor, options, { replacementOld: 'Magic Missile' })
    expect(restricted.replacementNewOptions).toEqual(['魔法护甲'])
    expect(actor).toEqual(before)
  })

  it('infers a legacy slot using canonical schools without inventing multiple off-school spells', () => {
    const plan = buildLevelUpSpellChoicePlan({ ...actor, class_resources: {} }, options, { replacementOld: 'Magic Missile' })
    expect(plan.replacementNewOptions).toContain('睡眠')
    expect(plan.thirdCaster.unrestrictedCount).toBe(0)
  })

  it('reports duplicate aliases and missing definitions without erasing old choices', () => {
    const broken = { ...actor, known_spells: ['Shield', id('shield'), '迷失的法术'] }
    const plan = buildLevelUpSpellChoicePlan(broken, options)
    expect(plan.identityError).toContain('同一法术')
    expect(plan.identityError).toContain('迷失的法术')
    expect(plan.replacementKnownOptions).toEqual(broken.known_spells)
  })

  it('recognizes the arcane trickster required cantrip under its ID', () => {
    const plan = buildLevelUpSpellChoicePlan({ ...actor, char_class: 'Rogue', subclass: 'Arcane Trickster' },
      { ...options, third_caster_rules: { Rogue: { ...rules, subclass: 'Arcane Trickster', required_cantrip: '法师之手' } } })
    expect(plan.thirdCaster.required_cantrip).toBeNull()
  })

  it('shows learned spells and feat spells only once, including saved names', () => {
    const record = { version: 1, bindings: { '旧飞弹': id('magic-missile') } }
    const args = { spells, knownSpells: ['旧飞弹', id('magic-missile'), 'Shield'], cantrips: [id('fire-bolt')], identityRecord: record }
    expect(getPlayerAvailableSpells(args).map(spell => spell.name)).toEqual(['守护屏障', '魔法飞弹', '火焰射线'])
    expect(getPlayerSpellIssues(args)).toEqual([])
    const feat = { name: 'Magic Initiate', cantrips: [id('light')], spell: '旧飞弹' }
    expect(getPlayerAvailableSpells({ spells, feats: [feat], identityRecord: record }).map(spell => spell.name)).toEqual(['魔法飞弹', '光亮术'])
    const character = { feats: [feat], class_resources: { spell_identity_record: record, magic_initiate_spell_uses_remaining: 1 } }
    expect(getMagicInitiateSpellCastInfo({ spell: spells[1], character }).canUse).toBe(true)
    expect(getMagicInitiateSpellCastInfo({ spell: spells[1], character, castLevel: 2 }).canUse).toBe(false)
    expect(spellNameMatches(spells[1], id('magic-missile'))).toBe(true)
  })

  it('does not replace an unresolved learned list with the entire class catalog', () => {
    const args = { spells, knownSpells: ['旧失传法术'], playerClass: 'Wizard' }
    expect(getPlayerAvailableSpells(args)).toEqual([])
    expect(getPlayerSpellIssues(args).join(' ')).toContain('原记录已保留')
  })

  it.each([
    { version: 2, bindings: {} },
    { version: 1, bindings: [] },
    { version: 1, bindings: { Shield: id('sleep') } },
  ])('blocks a conflicting saved record without granting a fallback list', record => {
    expect(createSpellReferences({ spells, record }).error).toBeTruthy()
    expect(getPlayerAvailableSpells({ spells, playerClass: 'Wizard', identityRecord: record })).toEqual([])
  })

  it('does not bind a 2014 identity to an explicit modern entry', () => {
    const refs = createSpellReferences({ spells: [{ ...spells[0], rules_version: '5e_2024' }] })
    expect(refs.resolve(id('shield'))).toBeNull()
  })
})
