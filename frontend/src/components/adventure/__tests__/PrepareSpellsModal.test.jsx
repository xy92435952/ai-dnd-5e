import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

const { charactersOptionsMock, pendingCommandMock } = vi.hoisted(() => ({
  charactersOptionsMock: vi.fn(),
  pendingCommandMock: vi.fn(),
}))

vi.mock('../../../api/client', () => ({
  charactersApi: {
    options: charactersOptionsMock,
    pendingCommand: pendingCommandMock,
  },
}))

import PrepareSpellsModal from '../PrepareSpellsModal'

const baseDerived = {
  spell_ability: 'wis',
  ability_modifiers: {
    wis: 3,
    cha: 2,
    int: 3,
  },
}

function renderModal(player, onSave = vi.fn(), onClose = vi.fn()) {
  render(
    <PrepareSpellsModal
      player={player}
      onSave={onSave}
      onClose={onClose}
    />,
  )
  return { onSave, onClose }
}

describe('PrepareSpellsModal', () => {
  it('locks a competing preparation while the saved activity can be continued or stopped', async () => {
    pendingCommandMock.mockReturnValue(JSON.stringify({ activity: { remaining_seconds: 12 } }))
    charactersOptionsMock.mockResolvedValue({ spell_preparation_type: { Wizard: 'spellbook' } })
    const { onSave } = renderModal({ id: 'waiting', char_class: 'Wizard', level: 3, derived: baseDerived,
      known_spells: ['魔法飞弹'], prepared_spells: ['魔法飞弹'] })
    await screen.findByRole('button', { name: '继续活动' })
    await waitFor(() => expect(screen.getByRole('button', { name: /魔法飞弹/ })).toBeDisabled())
    expect(screen.getByLabelText('保存准备法术')).toBeDisabled()
    expect(screen.getByRole('button', { name: '停止活动' })).toBeEnabled()
    fireEvent.click(screen.getByLabelText('保存准备法术'))
    expect(onSave).not.toHaveBeenCalled()
    pendingCommandMock.mockReset()
  })
  const missile = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, identity: {
    spell_id: '5e_2014:spell:magic-missile', canonical_name: 'Magic Missile',
    aliases: ['旧飞弹'], rules_version: '5e_2014', books: ['PHB2014'],
  } }

  it('keeps an ID-based preparation selected and submits the current name without changing the old sheet', async () => {
    charactersOptionsMock.mockResolvedValue({ spell_preparation_type: { Wizard: 'spellbook' }, class_spell_details: { Wizard: [missile] } })
    const player = { id: 'legacy', char_class: 'Wizard', level: 3, derived: baseDerived,
      known_spells: ['旧飞弹'], prepared_spells: ['5e_2014:spell:magic-missile'] }
    const before = structuredClone(player)
    const { onSave } = renderModal(player)
    await waitFor(() => expect(screen.getByRole('button', { name: /魔法飞弹/ })).toHaveAttribute('aria-pressed', 'true'))
    await act(async () => fireEvent.click(screen.getByLabelText('保存准备法术')))
    expect(onSave).toHaveBeenCalledWith(['魔法飞弹'])
    expect(player).toEqual(before)
  })

  it('shows missing old definitions and retains their saved preparation instead of silently dropping them', async () => {
    charactersOptionsMock.mockResolvedValue({ spell_preparation_type: { Wizard: 'spellbook' }, class_spell_details: { Wizard: [missile] } })
    const { onSave } = renderModal({ id: 'legacy', char_class: 'Wizard', level: 3, derived: baseDerived,
      known_spells: ['迷失的法术'], prepared_spells: ['迷失的法术'] })
    expect(await screen.findByRole('alert')).toHaveTextContent('原记录已保留')
    expect(screen.getByRole('button', { name: /迷失的法术/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('保存准备法术')).toBeDisabled()
    fireEvent.click(screen.getByLabelText('保存准备法术'))
    expect(onSave).not.toHaveBeenCalled()
  })

  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    cleanup()
  })

  it('offers only Artificer spell ranks and books available for daily preparation', async () => {
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Artificer: 'prepared' },
      class_spell_details: { Artificer: [
        { name: '易容术', level: 1 }, { name: '隐形术', level: 2 }, { name: '塔莎酸液', level: 1 },
      ] },
      spell_source_catalog: { 塔莎酸液: { books: ['TCE'] } },
    })
    const { onSave } = renderModal({
      id: 'artificer', char_class: '奇械师', level: 3, derived: { ...baseDerived, spell_ability: 'int' },
      known_spells: [], prepared_spells: [], spell_source_policy: { allowed_books: ['PHB2014', 'XGE'] },
    })
    fireEvent.click(await screen.findByRole('button', { name: '易容术' }))
    expect(screen.getByRole('status')).toHaveTextContent('1/4')
    expect(screen.queryByRole('button', { name: '隐形术' })).toBeNull()
    expect(screen.queryByRole('button', { name: '塔莎酸液' })).toBeNull()
    await act(async () => fireEvent.click(screen.getByLabelText('保存准备法术')))
    expect(onSave).toHaveBeenCalledWith(['易容术'])
  })

  it('shows domain spells outside the elective cap and submits only the daily choice', async () => {
    const disguise = { name: 'Disguise Self', level: 1, always_prepared: true, catalogued: true }
    const charm = { name: 'Charm Person', level: 1, always_prepared: true, catalogued: false }
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Cleric: 'prepared' },
      class_spell_details: { Cleric: [{ name: 'Bless', level: 1 }, disguise] },
      subclass_bonus_spell_details: { 'Trickery Domain': { 1: [charm, disguise] } },
    })
    const { onSave } = renderModal({
      id: 'cleric', char_class: 'Cleric', subclass: 'Trickery', level: 1, derived: baseDerived,
      prepared_spells: [disguise.name], always_prepared_spells: [disguise.name],
    })
    const always = await screen.findByRole('list', { name: '领域常备法术' })
    await within(always).findByText('Charm Person（暂未收录）')
    expect(within(always).getByText('Disguise Self')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Disguise Self' })).toBeNull()
    expect(screen.getByRole('status')).toHaveTextContent('0/4')
    fireEvent.click(screen.getByRole('button', { name: 'Bless' }))
    await act(async () => fireEvent.click(screen.getByLabelText('保存准备法术')))
    expect(onSave).toHaveBeenCalledWith(['Bless'])
  })

  it('surfaces prepared-caster subclass expanded spells', async () => {
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Cleric: 'prepared' },
      class_spell_details: {
        Cleric: [{ name: 'Bless', level: 1 }],
      },
      subclass_bonus_spell_details: {
        War: {
          1: [{ name: 'Divine Favor', level: 1 }],
        },
      },
    })
    const { onSave, onClose } = renderModal({
      id: 'cleric-1',
      name: 'War Cleric',
      char_class: 'Cleric',
      subclass: 'War',
      level: 1,
      known_spells: [],
      prepared_spells: [],
      derived: baseDerived,
    })

    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('每日准备')
    })
    expect(screen.getByRole('status')).toHaveTextContent('0/4')
    expect(screen.getByRole('status')).toHaveTextContent('2 个可选法术')
    expect(screen.getByLabelText('可准备法术列表')).toHaveAttribute('aria-live', 'polite')
    fireEvent.click(screen.getByRole('button', { name: '关闭准备法术' }))
    expect(onClose).toHaveBeenCalledTimes(1)

    fireEvent.click(await screen.findByRole('button', { name: 'Divine Favor' }))
    const actions = screen.getByRole('group', { name: '准备法术操作' })
    await act(async () => fireEvent.click(within(actions).getByRole('button', { name: '保存准备法术' })))

    expect(onSave).toHaveBeenCalledWith(['Divine Favor'])
  })

  it('keeps spellbook casters limited to known spellbook entries', async () => {
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Wizard: 'spellbook' },
      class_spell_details: {
        Wizard: [
          { name: 'Magic Missile', level: 1 },
          { name: 'Shield', level: 1 },
        ],
      },
    })
    renderModal({
      id: 'wizard-1',
      name: 'Spellbook Wizard',
      char_class: 'Wizard',
      level: 3,
      known_spells: ['Magic Missile'],
      prepared_spells: ['Magic Missile'],
      derived: {
        ...baseDerived,
        spell_ability: 'int',
      },
    })

    expect(await screen.findByText(/Magic Missile/)).toBeInTheDocument()
    await waitFor(() => expect(charactersOptionsMock).toHaveBeenCalledTimes(1))

    expect(screen.queryByText('Shield')).not.toBeInTheDocument()
  })

  it('locks known-spell casters to their full known list', async () => {
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Warlock: 'known' },
      class_spell_details: {
        Warlock: [
          { name: 'Hex', level: 1 },
          { name: 'Armor of Agathys', level: 1 },
          { name: 'Command', level: 1 },
        ],
      },
    })
    const { onSave } = renderModal({
      id: 'warlock-1',
      name: 'Pact Warlock',
      char_class: 'Warlock',
      level: 3,
      known_spells: ['Hex', 'Armor of Agathys'],
      prepared_spells: [],
      derived: {
        ...baseDerived,
        spell_ability: 'cha',
      },
    })

    const hex = await screen.findByRole('button', { name: /Hex/ })
    const armor = screen.getByRole('button', { name: /Armor of Agathys/ })

    expect(hex).toBeDisabled()
    expect(armor).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('已知施法者')
    expect(screen.getByRole('status')).toHaveTextContent('已知施法者无需每日准备')

    await act(async () => fireEvent.click(screen.getByLabelText('保存准备法术')))

    expect(onSave).toHaveBeenCalledWith(['Hex', 'Armor of Agathys'])
  })

  it('uses half-caster prepared spell limits for paladins', async () => {
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Paladin: 'prepared' },
      class_spell_details: {
        Paladin: [
          { name: 'Bless', level: 1 },
          { name: 'Command', level: 1 },
          { name: 'Cure Wounds', level: 1 },
          { name: 'Shield of Faith', level: 1 },
          { name: 'Wrathful Smite', level: 1 },
        ],
      },
    })
    const { onSave } = renderModal({
      id: 'paladin-1',
      name: 'Oath Paladin',
      char_class: 'Paladin',
      level: 5,
      known_spells: [],
      prepared_spells: [],
      derived: {
        ...baseDerived,
        spell_ability: 'cha',
      },
    })

    fireEvent.click(await screen.findByRole('button', { name: 'Bless' }))
    fireEvent.click(screen.getByRole('button', { name: 'Command' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cure Wounds' }))
    fireEvent.click(screen.getByRole('button', { name: 'Shield of Faith' }))

    expect(screen.getByRole('button', { name: 'Wrathful Smite' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Wrathful Smite' })).toHaveClass('capped')
    expect(screen.getByRole('status')).toHaveTextContent('4/4')

    await act(async () => fireEvent.click(screen.getByLabelText('保存准备法术')))

    expect(onSave).toHaveBeenCalledWith(['Bless', 'Command', 'Cure Wounds', 'Shield of Faith'])
  })
  it('explains a closed preparation window and prevents changes', async () => {
    charactersOptionsMock.mockResolvedValue({ spell_preparation_type: { Wizard: 'spellbook' } })
    const { onSave } = renderModal({ id: 'wizard', char_class: 'Wizard', known_spells: ['Shield'],
      preparation: { available: false, reason: '需要完成有效长休' } })
    expect(await screen.findByRole('button', { name: 'Shield' })).toBeDisabled()
    expect(screen.getByText('需要完成有效长休')).toBeInTheDocument()
    expect(screen.getByLabelText('保存准备法术')).toBeDisabled()
    fireEvent.click(screen.getByLabelText('保存准备法术'))
    expect(onSave).not.toHaveBeenCalled()
  })

  it('keeps one save in flight and reports an error without closing the list', async () => {
    charactersOptionsMock.mockResolvedValue({ spell_preparation_type: { Wizard: 'spellbook' } })
    let rejectSave
    const onSave = vi.fn(() => new Promise((resolve, reject) => { rejectSave = reject }))
    const { onClose } = renderModal({ id: 'wizard', char_class: 'Wizard', known_spells: ['Shield'],
      preparation: { available: true } }, onSave)
    fireEvent.click(await screen.findByRole('button', { name: 'Shield' }))
    fireEvent.click(screen.getByLabelText('保存准备法术'))
    fireEvent.click(screen.getByLabelText('保存准备法术'))
    expect(onSave).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('保存准备法术')).toBeDisabled()
    await act(async () => rejectSave(new Error('连接中断，请确认原操作')))
    expect(screen.getByRole('alert')).toHaveTextContent('连接中断，请确认原操作')
    expect(onClose).not.toHaveBeenCalled()
  })

})
