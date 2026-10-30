import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import RulesPanel from '../../components/RulesPanel'
import { defaultRulesProfile } from '../../data/rulesProfile'
import { spellSourceAllowed, filterFeatSpellSources } from '../spellSources'
import { buildLevelUpSpellChoicePlan } from '../levelUpSpellChoices'
import { buildCharacterCreateModel } from '../characterCreate'

afterEach(cleanup)
const catalog = { '吸收元素': { books: ['XGE'] }, '护盾': { books: ['PHB2014'] }, '丧钟': { books: ['XGE'] } }
const closed = { allowed_books: ['PHB2014'] }

describe('spell source policy', () => {
  it('shows the bounded scope and lets a host close XGE without changing other rules', () => {
    const onChange = vi.fn()
    render(<RulesPanel rules={defaultRulesProfile()} onChange={onChange} />)
    expect(screen.getByRole('checkbox', { name: 'Xanathar 扩展法术' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Tasha 扩展法术' })).not.toBeChecked()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Xanathar 扩展法术' }))
    expect(onChange.mock.calls[0][0]).toEqual({ ...defaultRulesProfile(), spell_sources: {
      rules_version: '5e_2014', scope: 'wizard_0_4', allowed_books: ['PHB2014'],
    } })
    expect(screen.getByText(/已学法术保留/)).toBeInTheDocument()
  })

  it('does not offer source changes to a room member or after the character is saved', () => {
    const { rerender } = render(<RulesPanel rules={{ spell_sources: closed }} />)
    expect(screen.getByRole('checkbox', { name: 'Xanathar 扩展法术', hidden: true })).toBeDisabled()
    rerender(<RulesPanel rules={defaultRulesProfile()} onChange={vi.fn()} sourcesReadOnly />)
    expect(screen.getByRole('checkbox', { name: 'Xanathar 扩展法术' })).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: /探索属性检定/ })).not.toBeDisabled()
  })

  it('filters new and feat spell choices, while leaving unaudited sources unclassified', () => {
    expect(spellSourceAllowed('吸收元素', catalog, closed)).toBe(false)
    expect(spellSourceAllowed('吸收元素', catalog)).toBe(true)
    expect(spellSourceAllowed('unknown', catalog, closed)).toBe(true)
    expect(filterFeatSpellSources({ Wizard: { cantrips: ['丧钟', '护盾'], spells: [{ name: '吸收元素' }] } }, catalog, closed))
      .toEqual({ Wizard: { cantrips: ['护盾'], spells: [] } })
  })

  it('keeps a previously learned closed-source spell in the replace-from list', () => {
    const result = buildLevelUpSpellChoicePlan({ char_class: 'Sorcerer', level: 3,
      known_spells: ['吸收元素'], preparation_type: 'known', spell_source_policy: closed }, {
      class_spell_details: { Sorcerer: [{ name: '吸收元素', level: 1 }, { name: '护盾', level: 1 }] },
      spell_source_catalog: catalog,
    })
    expect(result.replacementKnownOptions).toEqual(['吸收元素'])
    expect(result.replacementNewOptions).toEqual(['护盾'])
  })

  it('blocks a stale selection when the player closes its source during creation', () => {
    const args = { form: { char_class: 'Wizard', level: 1 }, options: {
      spellcaster_classes: ['Wizard'], starting_cantrips_count: { Wizard: 1 }, starting_spells_count: { Wizard: 1 },
      class_cantrips: { Wizard: ['丧钟'] }, class_spells: { Wizard: ['吸收元素', '护盾'] },
      spell_source_catalog: catalog,
    }, scoreMethod: 'pointbuy', scores: {}, chosenSkills: [], chosenFeats: [],
    chosenCantrips: ['丧钟'], chosenSpells: ['吸收元素'] }
    expect(buildCharacterCreateModel(args).step4Valid).toBe(true)
    expect(buildCharacterCreateModel({ ...args, rules: { spell_sources: closed } }))
      .toMatchObject({ availableCantrips: [], availableSpells: ['护盾'], step4Valid: false })
    expect(args.chosenSpells).toEqual(['吸收元素'])
  })
})
