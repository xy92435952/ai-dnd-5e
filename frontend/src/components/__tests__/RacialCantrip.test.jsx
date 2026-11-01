import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import RacialCantripChoice from '../RacialCantripChoice'
import RacialCantripLearningPanel from '../RacialCantripLearningPanel'
import { buildCharacterCreateModel } from '../../utils/characterCreate'
import { getPlayerAvailableSpells } from '../../utils/combat'
import { createCharacterCommands } from '../../api/characterCommands'

const { learn } = vi.hoisted(() => ({ learn: vi.fn() }))
vi.mock('../../api/client', () => ({ charactersApi: { learnRacialCantrip: learn } }))
const options = { class_cantrips: { Wizard: ['Fire Bolt', 'Toll the Dead'] },
  racial_cantrip_rules: { races: ['Elf', '精灵'] },
  spell_source_catalog: { 'Fire Bolt': { books: ['PHB2014'] }, 'Toll the Dead': { books: ['XGE'] } } }
const hero = { id: 'elf', level: 1, race: 'Elf', racial_cantrip_learning: { eligible: true, selected: null },
  spell_source_policy: { allowed_books: ['PHB2014'] } }
beforeEach(() => vi.clearAllMocks())

describe('High Elf cantrip learning', () => {
  it('requires a separate racial selection even for a noncaster', () => {
    const args = { form: { name: 'Elf', race: 'Elf', char_class: 'Fighter', level: 1 }, options,
      scoreMethod: 'pointbuy', scores: { str: 10, dex: 10, con: 10, int: 16, wis: 10, cha: 10 },
      chosenSkills: [], chosenCantrips: [], chosenSpells: [], chosenFeats: [], rules: { spell_sources: hero.spell_source_policy } }
    const missing = buildCharacterCreateModel(args)
    expect(missing.step1Valid).toBe(false)
    expect(missing.racialCantripPlan.options).toEqual(['Fire Bolt'])
    const selected = buildCharacterCreateModel({ ...args, form: { ...args.form, racial_cantrip: 'Fire Bolt' } })
    expect(selected.step1Valid).toBe(true)
    expect(selected.cantripCount).toBe(0)
    expect(selected.spellStep).toBe(-1)
  })
  it('offers an accessible choice without silently selecting the first spell', () => {
    const onChange = vi.fn()
    render(<RacialCantripChoice options={['Fire Bolt']} value="" onChange={onChange} />)
    expect(screen.getByRole('combobox', { name: '高等精灵种族戏法' })).toHaveValue('')
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Fire Bolt' } })
    expect(onChange).toHaveBeenCalledWith('Fire Bolt')
    expect(screen.getByText(/使用智力，不占职业戏法名额/)).toBeInTheDocument()
  })
  it('fills a missing grant once and refreshes the current sheet', async () => {
    const onChanged = vi.fn(); learn.mockResolvedValue({ character_snapshot: { ...hero, updated: true } })
    render(<RacialCantripLearningPanel character={hero} options={options} onChanged={onChanged} onError={vi.fn()} />)
    expect(screen.queryByRole('option', { name: 'Toll the Dead' })).not.toBeInTheDocument()
    expect(screen.getByRole('button')).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Fire Bolt' } })
    fireEvent.click(screen.getByRole('button'))
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith({ ...hero, updated: true }))
    expect(learn).toHaveBeenCalledWith('elf', { expected_level: 1, racial_cantrip: 'Fire Bolt' })
  })
  it.each(['combat', 'pending', 'selected', 'corrupt'])('does not permit learning during %s', mode => {
    const character = { ...hero, command_context: { combat_active: mode === 'combat' },
      racial_cantrip_learning: { ...hero.racial_cantrip_learning,
        selected: mode === 'selected' ? { name: 'Fire Bolt' } : null, error: mode === 'corrupt' ? '记录无法验证' : null } }
    render(<RacialCantripLearningPanel character={character} options={options} blocked={mode === 'pending'} onChanged={vi.fn()} onError={vi.fn()} />)
    const button = screen.queryByRole('button')
    if (button) expect(button).toBeDisabled()
    else expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(learn).not.toHaveBeenCalled()
  })
  it('shows the racial spell with server intelligence numbers in the combat list', () => {
    const spells = [{ name: '火焰射线', name_en: 'Fire Bolt', level: 0,
      identity: { rules_version: '5e_2014', spell_id: '5e_2014:spell:fire-bolt', aliases: ['Fire Bolt'] } }]
    const result = getPlayerAvailableSpells({ spells, playerClass: 'Fighter',
      racialCantrip: { version: 1, origin: 'high_elf', spell_id: '5e_2014:spell:fire-bolt' },
      cantripCasting: { 火焰射线: { spell_attack_bonus: 5, spell_save_dc: 13, learning_source: 'racial:high_elf' } } })
    expect(result).toHaveLength(1)
    expect(result[0]).toMatchObject({ spell_attack_bonus: 5, save_dc: 13, learning_source: 'racial:high_elf' })
  })
  it('retains the original unbound learning request after a lost response', async () => {
    const memory = new Map()
    const storage = { getItem: key => memory.get(key) || null, setItem: (key, value) => memory.set(key, value), removeItem: key => memory.delete(key) }
    const api = { get: vi.fn().mockResolvedValue(hero), post: vi.fn().mockRejectedValueOnce({ status: 503 }).mockResolvedValue({ selected: 'Fire Bolt' }) }
    const commands = createCharacterCommands(api, () => storage)
    await expect(commands.run('elf', 'post', 'racial-cantrip', { expected_level: 1, racial_cantrip: 'Fire Bolt' })).rejects.toMatchObject({ status: 503 })
    const original = api.post.mock.calls[0]
    expect(commands.pending('elf')).toBeTruthy()
    await commands.recover('elf')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(commands.pending('elf')).toBeNull()
  })
})
