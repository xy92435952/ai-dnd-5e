import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { buildCharacterCreateModel } from '../../utils/characterCreate'
import { buildLevelUpSpellChoicePlan } from '../../utils/levelUpSpellChoices'
import { illusionCantripPlan } from '../../utils/illusionCantrip'
import { createCharacterCommands } from '../../api/characterCommands'
import IllusionCantripLearningPanel from '../IllusionCantripLearningPanel'

const { learn } = vi.hoisted(() => ({ learn: vi.fn() }))
vi.mock('../../api/client', () => ({ charactersApi: { learnIllusionCantrip: learn } }))
const identity = (slug, canonical_name, books = ['PHB2014']) => ({
  rules_version: '5e_2014', spell_id: '5e_2014:spell:' + slug, canonical_name, books,
})
const options = { class_cantrips: { Wizard: ['次级幻象', '火焰射线', '修复术', '亡者丧钟'] },
  spellcaster_classes: ['Wizard'], starting_cantrips_count: { Wizard: 1 }, starting_spells_count: { Wizard: 0 },
  spell_source_catalog: {
    次级幻象: identity('minor-illusion', 'Minor Illusion'),
    火焰射线: identity('fire-bolt', 'Fire Bolt'),
    修复术: identity('mending', 'Mending'),
    亡者丧钟: identity('toll-the-dead', 'Toll the Dead', ['XGE']),
  } }
const hero = { id: 'illusionist', name: '法师', race: 'Human', char_class: 'Wizard', subclass: 'Illusion',
  level: 2, cantrips: ['Fire Bolt'], spell_source_policy: { allowed_books: ['PHB2014'] } }

it('keeps the extra creation selection outside the normal Wizard count', () => {
  const args = { form: { ...hero, racial_cantrip: 'Minor Illusion' }, options,
    chosenCantrips: ['火焰射线'], chosenSpells: [], chosenSkills: [], chosenFeats: [], scores: {},
    rules: { spell_sources: hero.spell_source_policy } }
  expect(buildCharacterCreateModel(args)).toMatchObject({
    cantripCount: 1, step4Valid: false, illusionPlan: { needsChoice: true, choices: ['修复术'] },
  })
  const model = buildCharacterCreateModel({ ...args, form: { ...args.form, illusion_cantrip: '修复术' } })
  expect(model).toMatchObject({ step4Valid: true, cantripCount: 1, illusionPlan: { selected: '修复术' } })
})

it('resolves alias and feat learning while leaving other schools unchanged', () => {
  expect(illusionCantripPlan(hero, options, '', {
    feats: [{ name: 'Magic Initiate', cantrips: ['Minor Illusion', 'Mending'] }],
  })).toMatchObject({ needsChoice: true, choices: [], valid: false })
  expect(illusionCantripPlan({ ...hero, subclass: 'Evocation' }, options)).toMatchObject({ active: false, valid: true })
  expect(illusionCantripPlan({ ...hero, level: 1 }, options)).toMatchObject({ active: false, valid: true })
})

it('validates the legacy selection and refreshes the current sheet', async () => {
  const character = { ...hero, derived: { illusion_cantrip: { needs_choice: true } } }
  const updated = { ...hero, level: 3 }
  learn.mockResolvedValueOnce({ character_snapshot: updated })
  const onChanged = vi.fn()
  render(<IllusionCantripLearningPanel character={character} options={options} onChanged={onChanged} onError={vi.fn()} />)
  const confirm = screen.getByRole('button', { name: '确认额外戏法' })
  expect(confirm).toBeDisabled()
  expect(screen.queryByRole('option', { name: '亡者丧钟' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '额外法师戏法' }), { target: { value: '修复术' } })
  fireEvent.click(confirm)
  await waitFor(() => expect(onChanged).toHaveBeenCalledWith(updated))
  expect(learn).toHaveBeenCalledWith(hero.id, { expected_level: 2, illusion_cantrip: '修复术' })
})

it('keeps the original unbound learning command across a lost response', async () => {
  const memory = new Map()
  const storage = { getItem: key => memory.get(key) || null, setItem: (key, value) => memory.set(key, value),
    removeItem: key => memory.delete(key) }
  const api = { get: vi.fn().mockResolvedValue(hero),
    post: vi.fn().mockRejectedValueOnce({ status: 503 }).mockResolvedValue({ selected: { name: '次级幻象' } }) }
  const commands = createCharacterCommands(api, () => storage)
  await expect(commands.run(hero.id, 'post', 'illusion-cantrip', { expected_level: 2 })).rejects.toMatchObject({ status: 503 })
  expect(commands.pending(hero.id)).toBeTruthy()
  expect(await commands.recover(hero.id)).toMatchObject({ character_snapshot: hero })
  expect(api.post.mock.calls[0]).toEqual(api.post.mock.calls[1])
  expect(commands.pending(hero.id)).toBeNull()
})

it('excludes the learned bonus from future ordinary cantrip choices', () => {
  const character = { ...hero, level: 3, derived: { illusion_cantrip: {
    selected: { spell_id: '5e_2014:spell:mending', name: '修复术' },
  } } }
  const next = buildLevelUpSpellChoicePlan(character, {
    ...options, cantrips_by_class_level: { Wizard: { 3: 3, 4: 4 } },
  })
  expect(next.cantripOptions).toContain('次级幻象')
  expect(next.cantripOptions).not.toContain('修复术')
})
