import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const {
  moduleGetMock,
  quickDraftMock,
  roomSetupMock,
  claimCharMock,
  optionsMock,
  veteransMock,
  createMock,
  generatePartyMock,
  createSessionMock,
} = vi.hoisted(() => ({
  moduleGetMock: vi.fn(),
  quickDraftMock: vi.fn(),
  roomSetupMock: vi.fn(),
  claimCharMock: vi.fn(),
  optionsMock: vi.fn(),
  veteransMock: vi.fn().mockResolvedValue([]),
  createMock: vi.fn(),
  generatePartyMock: vi.fn(),
  createSessionMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  modulesApi: {
    get: moduleGetMock,
  },
  charactersApi: {
    options: optionsMock,
    veterans: veteransMock,
    create: createMock,
    quickDraft: quickDraftMock,
    generateParty: generatePartyMock,
  },
  gameApi: {
    createSession: createSessionMock,
  },
  roomsApi: {
    characterSetup: roomSetupMock,
    claimChar: claimCharMock,
  },
}))

vi.mock('../../components/LegendForge', () => ({
  default: ({ open, onDone }) => open ? (
    <button type="button" data-testid="legend-forge" onClick={onDone}>
      forge done
    </button>
  ) : null,
}))

vi.mock('../../components/character-create/CharacterCreateStepBasics', () => ({
  default: ({ ctx }) => (
    <div data-testid="mock-basics">
      <button
        type="button"
        onClick={() => {
          ctx.setForm((form) => ({
            ...form,
            name: 'Mira',
            race: '人类',
            char_class: '战士',
            background: '士兵',
          }))
        }}
      >
        填充基础信息
      </button>
      <button type="button" onClick={() => ctx.setForm(previous => ({ ...previous,
        miniature: { source: 'preset', preset_id: 'guard', finish: 'basalt' } }))}>指定守卫棋子</button>
      <button type="button" onClick={() => ctx.setForm(form => ({ ...form, name: 'Mira', race: '人类',
        char_class: '术士', level: 3, metamagic_choices: [] }))}>填写待选超魔术士</button>
      <button type="button" onClick={() => ctx.setForm(form => ({ ...form,
        metamagic_choices: ['distant', 'subtle'] }))}>选择远程精妙</button>
      <button type="button" onClick={() => ctx.setForm(form => ({ ...form, name:'奥秘诗人', race:'人类',
        char_class:'吟游诗人', level:10 }))}>填写十级诗人</button>
    </div>
  ),
}))

vi.mock('../../components/character-create/CharacterCreateStepAbilities', () => ({
  default: () => <div data-testid="mock-abilities">能力值占位</div>,
}))

vi.mock('../../components/character-create/CharacterCreateStepSkills', () => ({
  default: () => <div data-testid="mock-skills">技能占位</div>,
}))

vi.mock('../../components/character-create/CharacterCreateStepEquipment', () => ({
  default: () => <div data-testid="mock-equipment">装备占位</div>,
}))

vi.mock('../../components/character-create/CharacterCreateStepSpells', async importOriginal => {
  const { default: Actual } = await importOriginal()
  return { default: ({ctx}) => ctx.classEnKey === 'Bard' ? <Actual ctx={ctx} /> : <div data-testid="mock-spells">法术占位</div> }
})

vi.mock('../../components/character-create/CharacterCreateStepFeats', () => ({
  default: () => <div data-testid="mock-feats">专长占位</div>,
}))

import CharacterCreate from '../CharacterCreate'
import starterCharacters from '../../data/starterCharacters.json'
import starterOptions from './fixtures/starterOptions.json'

function makeOptions(overrides = {}) {
  return {
    races: ['人类'],
    classes: ['战士'],
    backgrounds: ['士兵'],
    alignments: ['中立善良'],
    racial_bonuses: { '人类': { str: 1, dex: 1 } },
    racial_ability_bonuses: { '人类': { str: 1, dex: 1 } },
    class_skill_choices: {
      '战士': { count: 0, options: ['运动', '察觉'] },
      Fighter: { count: 0, options: ['运动', '察觉'] },
    },
    class_save_proficiencies: {
      '战士': ['str', 'con'],
      Fighter: ['str', 'con'],
    },
    all_skills: ['运动', '察觉'],
    class_cantrips: {},
    class_spells: {},
    starting_cantrips_count: {},
    starting_spells_count: {},
    spellcaster_classes: [],
    fighting_style_classes: {},
    asi_levels: [4, 8, 12, 16, 19],
    asi_levels_fighter: [4, 6, 8, 12, 14, 16, 19],
    asi_levels_rogue: [4, 8, 10, 12, 16, 19],
    ...overrides,
  }
}

function renderCreate(route = '/setup/mod-1') {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <Routes>
        <Route path="/setup/:moduleId" element={<CharacterCreate />} />
        <Route path="/room/:sessionId" element={<div data-testid="room-route">room loaded</div>} />
        <Route path="/adventure/:sessionId" element={<div data-testid="adventure-route">adventure loaded</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

async function loadCharacterCreate() {
  const view = renderCreate()
  expect(screen.getByRole('status')).toHaveClass('create-loading-text')
  await screen.findByText('A Very Long Candlekeep Forge Module Name')
  return view
}

async function fillAndAdvanceToConfirm() {
  await screen.findByText('A Very Long Candlekeep Forge Module Name')
  fireEvent.click(screen.getByRole('button', { name: '填充基础信息' }))
  await waitFor(() => {
    expect(screen.getByLabelText('英雄预览：Mira')).toHaveClass('hero-preview')
  })
  fireEvent.click(screen.getByRole('button', { name: /能力值/ }))
  fireEvent.click(screen.getByRole('button', { name: /技能熟练/ }))
  fireEvent.click(screen.getByRole('button', { name: /装备选择/ }))
}

describe('CharacterCreate shell polish', () => {
  it('passes the actual Magical Secrets choices through the page and blocks an incomplete pair',async()=>{
    optionsMock.mockResolvedValue(makeOptions({spellcaster_classes:['Bard'],
      starting_spell_progression:{Bard:{10:{cantrips:0,spells:0}}},
      magical_secrets_rules:{grants:{bard_10:{level:10,max_spell_level:5,counts_against_known:true}},
        spells:[{name:'Fireball',spell_id:'fireball',level:3},{name:'Mending',spell_id:'mending',level:0}]},
      class_skill_choices:{Bard:{count:0,options:[]}}}))
    renderCreate()
    await screen.findByText('A Very Long Candlekeep Forge Module Name')
    fireEvent.click(screen.getByRole('button',{name:'填写十级诗人'}))
    for(const name of ['能力值 ▶','技能熟练 ▶','装备选择 ▶','法术选择 ▶']) fireEvent.click(screen.getByRole('button',{name}))
    expect(screen.getByRole('heading',{name:'魔法奥秘 · 10级'})).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('本组选择'),{target:{value:'choose'}})
    expect(screen.getByRole('button',{name:'专长/属性提升 ▶'})).toBeDisabled()
    fireEvent.change(screen.getByLabelText('魔法奥秘 · 10级 · 法术 1'),{target:{value:'Fireball'}})
    fireEvent.change(screen.getByLabelText('魔法奥秘 · 10级 · 法术 2'),{target:{value:'Mending'}})
    expect(screen.getByRole('button',{name:'专长/属性提升 ▶'})).toBeEnabled()
  })
  beforeEach(() => {
    vi.clearAllMocks()
    moduleGetMock.mockResolvedValue({
      id: 'mod-1',
      name: 'A Very Long Candlekeep Forge Module Name',
      level_min: 1,
      level_max: 3,
      recommended_party_size: 4,
    })
    roomSetupMock.mockResolvedValue({
      id: 'mod-1', name: 'A Very Long Candlekeep Forge Module Name',
      level_min: 1, level_max: 3, recommended_party_size: 4,
    })
    claimCharMock.mockResolvedValue({ claimed: true })
    optionsMock.mockResolvedValue(makeOptions())
    createMock.mockResolvedValue({
      id: 'char-1',
      name: 'Mira',
      race: '人类',
      char_class: '战士',
      level: 1,
    })
    generatePartyMock.mockResolvedValue({
      companions: [
        { id: 'ally-1', name: 'Kara', char_class: '牧师', race: '矮人', level: 1 },
      ],
    })
    createSessionMock.mockResolvedValue({ session_id: 'session-1' })
  })

  async function mirror(room = false) {
    const starter = starterCharacters.find(item => item.id === 'cleric')
    const hero = { ...starter.character, name: '晨光', char_class: starter.class_zh, background: starter.background_zh,
      race: '人类', module_id: 'mod-1', feats: [], catchphrase: '黎明将至', room_session_id: room ? 'room-1' : null }
    const standard = Object.fromEntries(Object.entries(hero.ability_scores).map(([key, value]) =>
      [key, [15, 14, 13, 12, 10, 8].indexOf(value)]))
    optionsMock.mockResolvedValue(starterOptions)
    quickDraftMock.mockResolvedValue({ character_request: hero, preview: {
      standard_assignment: standard, final_scores: hero.ability_scores, passive_highlights: [], hp_max: 10, ac: 16,
    } })
    renderCreate('/setup/mod-1?mode=quick' + (room ? '&roomSession=room-1' : ''))
    fireEvent.click(await screen.findByText(/凝视铜镜生成英雄/))
    await screen.findByText(/一键铸造/)
    expect(screen.getByTestId('mock-basics')).toBeInTheDocument()
    return hero
  }

  it('starts a party from the mirror and retries the failed session step without recreating anyone', async () => {
    const hero = await mirror()
    fireEvent.change(screen.getByLabelText(/同行人数/), { target: { value: '2' } })
    createSessionMock.mockRejectedValueOnce(new Error('暂未开团'))
    fireEvent.click(screen.getByText(/一键铸造/))
    expect(await screen.findByText('暂未开团')).toBeInTheDocument()
    fireEvent.click(screen.getByText(/一键铸造/))
    fireEvent.click(await screen.findByTestId('legend-forge'))
    expect(await screen.findByTestId('adventure-route')).toBeInTheDocument()
    expect(createMock).toHaveBeenCalledWith(hero)
    expect(createMock).toHaveBeenCalledOnce()
    expect(generatePartyMock).toHaveBeenCalledOnce()
    expect(createSessionMock).toHaveBeenCalledWith(expect.objectContaining({ companion_ids: ['ally-1'], save_name: '晨光的冒险' }))
  })

  it('claims the room seat from a quick draft without creating a session', async () => {
    const hero = await mirror(true)
    fireEvent.click(screen.getByText(/一键铸造/))
    expect(await screen.findByTestId('room-route')).toBeInTheDocument()
    expect(createMock).toHaveBeenCalledWith(hero)
    expect(claimCharMock).toHaveBeenCalledWith('room-1', 'char-1')
    expect(createSessionMock).not.toHaveBeenCalled()
  })

  it('loads mirror spells, standard scores and background into the editable creation flow', async () => {
    const hero = await mirror()
    fireEvent.click(screen.getByText('载入下方表单微调细节'))
    for (const name of [/能力值/, /技能熟练/, /装备选择/, /法术选择/, /确认并选择队伍/]) {
      fireEvent.click(screen.getByRole('button', { name }))
    }
    await waitFor(() => expect(createMock).toHaveBeenCalledWith(expect.objectContaining({
      name: '晨光', ability_scores: hero.ability_scores, cantrips: hero.cantrips, known_spells: hero.known_spells,
      subclass: 'Life', catchphrase: hero.catchphrase, proficient_skills: hero.proficient_skills,
    })))
  })

  it.each(starterCharacters)('creates the editable $label preset without clearing choices during the class change', async preset => {
    optionsMock.mockResolvedValue(starterOptions)
    renderCreate()
    fireEvent.click(await screen.findByRole('button', { name: '指定守卫棋子' }))
    fireEvent.click(await screen.findByRole('button', { name: preset.label }))
    await waitFor(() => expect(screen.getByLabelText(`英雄预览：${preset.character.name}`)).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: /能力值/ }))
    fireEvent.click(screen.getByRole('button', { name: /技能熟练/ }))
    fireEvent.click(screen.getByRole('button', { name: /装备选择/ }))
    if (preset.id === 'cleric') fireEvent.click(screen.getByRole('button', { name: /法术选择/ }))
    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))
    await waitFor(() => expect(createMock).toHaveBeenCalledWith(expect.objectContaining({
      name: preset.character.name, ability_scores: preset.character.ability_scores,
      miniature: { source: 'preset', preset_id: 'guard', finish: 'basalt' },
      proficient_skills: preset.character.proficient_skills, known_spells: preset.character.known_spells,
      cantrips: preset.character.cantrips, bonus_languages: preset.character.bonus_languages,
      subclass: preset.character.subclass,
    })))
    fireEvent.click(await screen.findByRole('button', { name: '1 人' }))
    fireEvent.click(screen.getByRole('button', { name: /DM\s*风格.*▶/ }))
    fireEvent.click(screen.getByRole('button', { name: /开始冒险/ }))
    await waitFor(() => expect(createSessionMock).toHaveBeenCalledWith(expect.objectContaining({ companion_ids: [] })))
    expect(generatePartyMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('blocks incomplete metamagic in the real page navigation and sends the chosen pair', async () => {
    optionsMock.mockResolvedValue(makeOptions({ class_skill_choices: { Sorcerer: { count: 0, options: [] } } }))
    await loadCharacterCreate()
    fireEvent.click(screen.getByRole('button', { name: '填写待选超魔术士' }))
    expect(screen.getByRole('button', { name: /能力值/ })).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('选满 2 项不同超魔')
    expect(createMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '选择远程精妙' }))
    expect(screen.getByRole('button', { name: /能力值/ })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: /能力值/ }))
    fireEvent.click(screen.getByRole('button', { name: /技能熟练/ }))
    fireEvent.click(screen.getByRole('button', { name: /装备选择/ }))
    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))
    await waitFor(() => expect(createMock).toHaveBeenCalledWith(expect.objectContaining({
      char_class: '术士', level: 3, metamagic_choices: ['distant', 'subtle'],
    })))
    cleanup()
  })

  it('renders the loading state and stable create shell after module load', async () => {
    const { container } = await loadCharacterCreate()

    expect(moduleGetMock).toHaveBeenCalledTimes(1)
    expect(optionsMock).toHaveBeenCalledTimes(1)

    const page = screen.getByRole('main', { name: '角色创建' })
    expect(page).toHaveClass('create-scene')
    expect(screen.getByRole('banner', { name: '角色创建概要' })).toHaveClass('create-header')
    expect(screen.getByRole('button', { name: /返回/ })).toHaveClass('create-back-button')
    expect(container.querySelector('.create-module-title')).toHaveTextContent('A Very Long Candlekeep Forge Module Name')
    expect(container.querySelector('.create-module-meta')).toHaveTextContent('推荐等级 Lv 1-3')

    const steps = screen.getByRole('navigation', { name: '角色创建步骤' })
    expect(steps).toHaveClass('create-steps')
    expect(steps.querySelector('.step-dot.cur')).toHaveAttribute('aria-current', 'step')
    expect(screen.getByRole('region', { name: '角色创建当前步骤' })).toHaveClass('create-scroll')
    expect(screen.getByRole('navigation', { name: '角色创建导航' })).toHaveClass('create-nav')
    expect(container.querySelector('.step-counter-label')).toHaveTextContent('基础信息')
    expect(screen.getByRole('button', { name: /能力值/ })).toHaveClass('create-nav-next')

    cleanup()
  })

  it('loads room-safe creation data and submits the room context before claiming the character', async () => {
    renderCreate('/setup/mod-1?roomSession=room-1')
    await fillAndAdvanceToConfirm()
    expect(roomSetupMock).toHaveBeenCalledWith('room-1')
    expect(moduleGetMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /确认并返回房间/ }))
    await screen.findByTestId('room-route')
    expect(createMock).toHaveBeenCalledWith(expect.objectContaining({ module_id: 'mod-1', room_session_id: 'room-1' }))
    expect(claimCharMock).toHaveBeenCalledWith('room-1', 'char-1')
    expect(generatePartyMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('shows a room loading error with retry instead of an endless spinner', async () => {
    roomSetupMock.mockRejectedValueOnce(new Error('暂时无法连接房间'))
    renderCreate('/setup/mod-1?roomSession=room-1')
    expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法连接房间')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '返回房间' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }))
    await screen.findByText('A Very Long Candlekeep Forge Module Name')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(roomSetupMock).toHaveBeenCalledTimes(2)
    expect(moduleGetMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('rejects a module mismatch and returns to the original room', async () => {
    roomSetupMock.mockResolvedValueOnce({ id: 'other-module', name: 'Other' })
    renderCreate('/setup/mod-1?roomSession=room-1')
    expect(await screen.findByRole('alert')).toHaveTextContent('房间与模组不匹配')
    fireEvent.click(screen.getByRole('button', { name: '返回房间' }))
    await screen.findByTestId('room-route')
    expect(createMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('shows hero preview, confirm action, and DM style shell without changing creation contracts', async () => {
    const { container } = renderCreate()
    await fillAndAdvanceToConfirm()

    const confirm = screen.getByRole('button', { name: /确认并选择队伍/ })
    expect(confirm).toHaveClass('create-nav-confirm')
    fireEvent.click(confirm)

    await waitFor(() => {
      expect(createMock).toHaveBeenCalledWith(expect.objectContaining({
        module_id: 'mod-1',
        name: 'Mira',
        race: '人类',
        char_class: '战士',
        proficient_skills: [],
      }))
      expect(generatePartyMock).not.toHaveBeenCalled()
    })

    fireEvent.click(await screen.findByRole('button', { name: '2 人' }))
    fireEvent.click(screen.getByRole('button', { name: '生成 AI 队友' }))
    await waitFor(() => expect(generatePartyMock).toHaveBeenCalledWith(expect.objectContaining({ party_size: 2 })))
    await waitFor(() => expect(screen.getByRole('button', { name: /DM\s*风格.*▶/ })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: /DM\s*风格.*▶/ }))

    const styles = screen.getByRole('list', { name: 'DM 风格选项' })
    expect(styles).toHaveClass('create-dm-style-grid')
    const classic = within(styles).getByRole('button', { name: /经典桌游/ })
    const epic = within(styles).getByRole('button', { name: /史诗 CRPG/ })
    expect(classic).toHaveClass('create-dm-style-card')
    expect(classic).toHaveAttribute('aria-pressed', 'true')
    expect(classic).toHaveAttribute('data-style-key', 'classic')
    expect(classic.querySelector('.create-dm-style-label')).toHaveTextContent('经典桌游')
    fireEvent.click(epic)
    expect(epic).toHaveAttribute('data-selected', 'true')
    expect(epic).toHaveAttribute('data-style-key', 'epic_crpg')
    expect(container.querySelector('.create-dm-style-current')).toHaveAttribute('data-style-key', 'epic_crpg')
    expect(container.querySelector('.create-dm-style-current')).toHaveTextContent('史诗 CRPG')

    const criticalRule = screen.getByRole('checkbox', { name: /探索属性检定自然/ })
    expect(criticalRule).not.toBeChecked()
    fireEvent.click(criticalRule)
    const start = screen.getByRole('button', { name: /开始冒险/ })
    expect(start).toHaveClass('create-nav-start')
    fireEvent.click(start)
    await waitFor(() => {
      expect(createSessionMock).toHaveBeenCalledWith(expect.objectContaining({
        module_id: 'mod-1',
        player_character_id: 'char-1',
        companion_ids: ['ally-1'],
        save_name: 'Mira的冒险',
        dm_style: 'epic_crpg',
        rules: { ruleset_id: 'dnd5e-2014', version: 1, house_rules: { ability_check_critical_outcomes: true },
          spell_sources: { rules_version: '5e_2014', scope: 'wizard_0_4', allowed_books: ['PHB2014', 'XGE'] } },
      }))
    })
    fireEvent.click(await screen.findByTestId('legend-forge'))
    expect(await screen.findByTestId('adventure-route')).toHaveTextContent('adventure loaded')

    cleanup()
  })

  it('submits the selected veterans legacy with the normal character creation flow', async () => {
    veteransMock.mockResolvedValueOnce([
      { id: 'veteran', name: '安朵', background: '士兵', chronicle_legacy: [{ title: '破晓天命掷骰者' }] },
      { id: 'no-legacy', name: '新秀', chronicle_legacy: [] },
    ])
    renderCreate()
    const inherit = await screen.findByRole('combobox', { name: '传承老兵印记' })
    expect(screen.getByRole('option', { name: '安朵 · 破晓天命掷骰者' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: '新秀' })).not.toBeInTheDocument()
    fireEvent.change(inherit, { target: { value: 'veteran' } })
    await fillAndAdvanceToConfirm()
    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))
    await waitFor(() => expect(createMock).toHaveBeenCalledWith(expect.objectContaining({
      inherit_from_character_id: 'veteran', name: 'Mira',
    })))
    cleanup()
  })

  it('starts a one-character adventure without requesting AI companions', async () => {
    renderCreate()
    await fillAndAdvanceToConfirm()
    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))
    fireEvent.click(await screen.findByRole('button', { name: '1 人' }))
    expect(screen.getByText('你将独自冒险，由 AI 地下城主主持游戏。')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '生成 AI 队友' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /DM\s*风格.*▶/ }))
    fireEvent.click(screen.getByRole('button', { name: /开始冒险/ }))
    await waitFor(() => expect(createSessionMock).toHaveBeenCalledWith(expect.objectContaining({
      player_character_id: 'char-1', companion_ids: [],
      rules: { ruleset_id: 'dnd5e-2014', version: 1, house_rules: { ability_check_critical_outcomes: false },
        spell_sources: { rules_version: '5e_2014', scope: 'wizard_0_4', allowed_books: ['PHB2014', 'XGE'] } },
    })))
    expect(generatePartyMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('clears generated companions when switching to solo and requires regeneration for a different size', async () => {
    renderCreate()
    await fillAndAdvanceToConfirm()
    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))
    fireEvent.click(await screen.findByRole('button', { name: '2 人' }))
    fireEvent.click(screen.getByRole('button', { name: '生成 AI 队友' }))
    await screen.findByText('Kara')
    fireEvent.click(screen.getByRole('button', { name: '3 人' }))
    expect(screen.queryByText('Kara')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /DM\s*风格.*▶/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '1 人' }))
    fireEvent.click(screen.getByRole('button', { name: /DM\s*风格.*▶/ }))
    fireEvent.click(screen.getByRole('button', { name: /开始冒险/ }))
    await waitFor(() => expect(createSessionMock).toHaveBeenCalledWith(expect.objectContaining({ companion_ids: [] })))
    expect(generatePartyMock).toHaveBeenCalledTimes(1)
    cleanup()
  })

  it('allows retry after companion generation fails while preserving the solo option', async () => {
    generatePartyMock.mockRejectedValueOnce(new Error('provider unavailable'))
    renderCreate()
    await fillAndAdvanceToConfirm()
    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))
    fireEvent.click(await screen.findByRole('button', { name: '2 人' }))
    fireEvent.click(screen.getByRole('button', { name: '生成 AI 队友' }))
    await waitFor(() => expect(screen.getAllByRole('alert')[0]).toHaveTextContent('provider unavailable'))
    expect(screen.getByRole('button', { name: /DM\s*风格.*▶/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '生成 AI 队友' }))
    await screen.findByText('Kara')
    expect(screen.getByRole('button', { name: /DM\s*风格.*▶/ })).toBeEnabled()
    cleanup()
  })

  it('renders a stable error alert when character creation fails', async () => {
    createMock.mockRejectedValue(new Error('创建失败'))
    renderCreate()
    await fillAndAdvanceToConfirm()

    fireEvent.click(screen.getByRole('button', { name: /确认并选择队伍/ }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveClass('create-error')
    expect(alert.querySelector('.create-error-text')).toHaveTextContent('! 创建失败')
    expect(screen.getByRole('button', { name: /确认并选择队伍/ })).toHaveClass('create-nav-confirm')

    cleanup()
  })
})
