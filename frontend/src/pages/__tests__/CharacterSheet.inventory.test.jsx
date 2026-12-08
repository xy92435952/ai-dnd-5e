import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, cleanup, within } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const {
  characterFixture,
  charactersGetMock,
  charactersOptionsMock,
  equipItemMock,
  levelUpMock,
  pendingCommandMock,
  recoverCommandMock,
  useItemMock,
  gameGetSessionMock,
} = vi.hoisted(() => ({
  characterFixture: {
    id: 'char-1',
    is_player: true,
    name: '测试战士',
    race: 'Human',
    char_class: 'Fighter',
    level: 1,
    ability_scores: { str: 16, dex: 14, con: 15, int: 10, wis: 12, cha: 8 },
    derived: {
      hp_max: 12,
      ac: 12,
      initiative: 2,
      proficiency_bonus: 2,
      ability_modifiers: { str: 3, dex: 2, con: 2, int: 0, wis: 1, cha: -1 },
      saving_throws: { str: 5, con: 4 },
      spell_slots_max: {},
    },
    hp_current: 4,
    equipment: {
      gold: 10,
      shield: { name: 'Shield', zh: '盾牌', ac: 2, equipped: false },
      gear: [{ name: 'Healing Potion', zh: '治疗药水', consumable: true, cost: 50 }],
    },
    spell_slots: {},
    proficient_skills: ['运动', '感知'],
    proficient_saves: ['str', 'con'],
    conditions: [],
  },
  charactersGetMock: vi.fn(),
  charactersOptionsMock: vi.fn(),
  equipItemMock: vi.fn(),
  levelUpMock: vi.fn(),
  pendingCommandMock: vi.fn(),
  recoverCommandMock: vi.fn(),
  useItemMock: vi.fn(),
  gameGetSessionMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  charactersApi: {
    get: charactersGetMock,
    options: charactersOptionsMock,
    getShopInventory: vi.fn(),
    equipItem: equipItemMock,
    levelUp: levelUpMock,
    pendingCommand: pendingCommandMock,
    recoverCommand: recoverCommandMock,
    useItem: useItemMock,
    sellItem: vi.fn(),
    transferItem: vi.fn(),
    buyItem: vi.fn(),
    updateAmmo: vi.fn(),
  },
  gameApi: {
    getSession: gameGetSessionMock,
  },
}))

vi.mock('../../components/Portrait', () => ({
  default: () => <div data-testid="portrait" />,
}))

import CharacterSheet from '../CharacterSheet'

describe('CharacterSheet inventory integration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    pendingCommandMock.mockReturnValue(null)
    charactersGetMock.mockResolvedValue(characterFixture)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Fighter: null },
      class_spell_details: {},
      class_cantrips: {},
    })
    gameGetSessionMock.mockResolvedValue({
      player: characterFixture,
      companions: [{ id: 'ally-1', name: '测试队友' }],
    })
    equipItemMock.mockResolvedValue({
      equipment: {
        ...characterFixture.equipment,
        shield: { name: 'Shield', zh: '盾牌', ac: 2, equipped: true },
      },
      derived: { ...characterFixture.derived, ac: 14 },
    })
    useItemMock.mockResolvedValue({
      item: 'Healing Potion',
      heal_amount: 5,
      hp_after: 9,
      equipment: {
        ...characterFixture.equipment,
        gear: [],
      },
    })
  })

  it('displays a Life cleric and standard languages in Chinese with the original sheet data', async () => {
    charactersGetMock.mockResolvedValue({ ...characterFixture, char_class: 'Cleric', subclass: 'LIFE',
      languages: ['Common', 'Celestial', 'Dwarvish', 'Elvish', 'Ash Cant'],
      derived: { ...characterFixture.derived, caster_type: 'full' } })
    charactersOptionsMock.mockResolvedValue({ spell_preparation_type: { Cleric: 'prepared' } })
    render(<MemoryRouter initialEntries={['/character/char-1']}><Routes>
      <Route path="/character/:characterId" element={<CharacterSheet />} />
    </Routes></MemoryRouter>)

    const identity = await screen.findByRole('region', { name: '角色身份' })
    expect(identity).toHaveTextContent('人类 · 牧师 · 1 级')
    expect(identity).toHaveTextContent('生命领域')
    expect(screen.getByRole('region', { name: '职业特性' })).toHaveTextContent('全施法者')
    const languageList = screen.getByRole('list', { name: '语言列表' })
    expect(within(languageList).getAllByRole('listitem').map(item => item.textContent))
      .toEqual(['通用语', '天界语', '矮人语', '精灵语', 'Ash Cant'])
    expect(await screen.findByText('牧师 · 准备施法')).toBeInTheDocument()
    cleanup()
  })

  it('displays Ranger bonus spells separately and labels a missing catalogue entry', async () => {
    charactersGetMock.mockResolvedValue({ ...characterFixture, char_class: 'Ranger', subclass: 'Gloom Stalker',
      level: 5, known_spells: ['Cure Wounds', 'Disguise Self'], bonus_known_spells: ['Disguise Self'] })
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Ranger: 'known' },
      subclass_bonus_spell_details: { 'Gloom Stalker': {
        3: [{ name: 'Disguise Self', level: 1, bonus_known: true }],
        5: [{ name: 'Rope Trick', level: 2, bonus_known: true, catalogued: false }],
      } },
    })
    render(<MemoryRouter initialEntries={['/character/char-1']}><Routes><Route path="/character/:characterId" element={<CharacterSheet />} /></Routes></MemoryRouter>)
    const bonus = await screen.findByRole('list', { name: '子职业额外已知法术' })
    expect(within(bonus).getByText('Rope Trick（暂未收录）')).toBeInTheDocument()
    expect(within(bonus).getByText('Disguise Self')).toBeInTheDocument()
    const normal = screen.getByRole('list', { name: '已知法术列表' })
    expect(within(normal).getByText('Cure Wounds')).toBeInTheDocument()
    expect(within(normal).queryByText('Disguise Self')).toBeNull()
  })

  it('keeps legacy metamagic filling available at level twenty without offering level twenty-one', async () => {
    charactersGetMock.mockResolvedValue({ ...characterFixture, char_class: 'Sorcerer', level: 20,
      class_resources: { sorcery_points: 0 } })
    render(<MemoryRouter initialEntries={['/character/char-1']}><Routes><Route path="/character/:characterId" element={<CharacterSheet />} /></Routes></MemoryRouter>)
    await screen.findByText('已达到20级。')
    expect(screen.queryByRole('button', { name: '升级' })).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '超魔学习' })).toHaveTextContent('还有 2 项可补选')
    expect(screen.getByRole('button', { name: '确认补选超魔' })).toBeDisabled()
    cleanup()
  })

  it('does not offer an unearned in-campaign level', async () => {
    charactersGetMock.mockResolvedValue({ ...characterFixture, advancement: { mode: 'milestone', configured: true, available: false, level_cap: 1 } })
    render(<MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}><Routes><Route path="/character/:characterId" element={<CharacterSheet />} /></Routes></MemoryRouter>)
    await screen.findByText('完成下一阶段成长里程碑后开放升级。')
    expect(screen.getByRole('button', { name: '升级' })).toBeDisabled()
  })

  it.each([undefined, { mode: 'milestone', configured: true, available: true, level_cap: 2 }])('sends the displayed level to the persistent command API (%j)', async advancement => {
    charactersGetMock.mockResolvedValue({ ...characterFixture, advancement })
    levelUpMock.mockResolvedValueOnce({ character: { ...characterFixture, level: 2, advancement: { mode: 'milestone', available: false, configured: true, level_cap: 2 } }, level_up_details: { new_level: 2, hp_gain: 8 } })
    render(<MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}><Routes><Route path="/character/:characterId" element={<CharacterSheet />} /></Routes></MemoryRouter>)
    await screen.findByText(characterFixture.name)
    fireEvent.click(screen.getByRole('button', { name: '升级' }))
    await waitFor(() => expect(levelUpMock).toHaveBeenCalledTimes(1))
    expect(levelUpMock.mock.calls[0][1]).toMatchObject({ expected_level: 1, use_average_hp: true })
  })

  it('restores an unresolved upgrade after remount and shows the current snapshot', async () => {
    pendingCommandMock.mockReturnValue(JSON.stringify({ path: 'level-up', body: { expected_level: 1, request_id: 'saved-upgrade' } }))
    const current = { ...characterFixture, level: 2, hp_current: 3 }
    charactersGetMock.mockResolvedValue(current)
    recoverCommandMock.mockImplementation(async () => {
      pendingCommandMock.mockReturnValue(null)
      window.dispatchEvent(new Event('character-command-change'))
      return { character: { ...current, hp_current: 12 }, character_snapshot: current, level_up_details: { new_level: 2 } }
    })
    const renderSheet = () => render(<MemoryRouter initialEntries={['/character/char-1']}><Routes><Route path="/character/:characterId" element={<CharacterSheet />} /></Routes></MemoryRouter>)
    renderSheet()
    await screen.findByRole('button', { name: '确认升级结果' })
    cleanup()
    renderSheet()
    const recover = await screen.findByRole('button', { name: '确认升级结果' })
    expect(screen.getByRole('button', { name: '升级' })).toBeDisabled()
    fireEvent.click(recover)
    await screen.findByText('升级结果已确认')
    expect(recoverCommandMock).toHaveBeenCalledWith('char-1')
    expect(levelUpMock).not.toHaveBeenCalled()
    expect(screen.getByRole('listitem', { name: '生命值 3 / 12' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认升级结果' })).not.toBeInTheDocument()
  })

  it('displays a characters inherited title, scar, and source module', async () => {
    charactersGetMock.mockResolvedValueOnce({ ...characterFixture, chronicle_legacy: [{
      id: 'old-memory', title: '兵不血刃的调停官', scar: '暗金誓约印记', module_name: '灰灯矿井',
    }] })
    render(<MemoryRouter initialEntries={['/character/char-1']}>
      <Routes><Route path="/character/:characterId" element={<CharacterSheet />} /></Routes>
    </MemoryRouter>)
    const legacy = await screen.findByRole('region', { name: '传奇头衔与伤疤传承' })
    expect(within(legacy).getByText('兵不血刃的调停官')).toBeInTheDocument()
    expect(within(legacy).getByText('暗金誓约印记')).toBeInTheDocument()
    expect(within(legacy).getByText('来自「灰灯矿井」')).toBeInTheDocument()
    cleanup()
  })

  it('renders responsive sheet shell and major stat grids', async () => {
    const detailedCharacter = {
      ...characterFixture,
      fighting_style: 'Defense',
      feats: [{ name: 'Alert' }],
      subclass: 'Champion',
      languages: ['Common', 'Elvish'],
      tool_proficiencies: ['Thieves Tools'],
      conditions: ['Poisoned', 'stoneskin'],
      condition_durations: { Poisoned: 2, stoneskin: { duration_rounds: 600, source_id: 'private-source' } },
      derived: {
        ...characterFixture.derived,
        caster_type: 'martial',
      },
    }
    charactersGetMock.mockResolvedValue(detailedCharacter)
    charactersOptionsMock.mockResolvedValue({ feats: { Alert: { zh: '警觉' } } })
    gameGetSessionMock.mockResolvedValue({
      player: detailedCharacter,
      companions: [{ id: 'ally-1', name: '测试队友' }],
    })
    const { container } = render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    expect(screen.getByRole('status')).toHaveClass('character-sheet-loading-text')
    await screen.findByText(detailedCharacter.name)

    expect(screen.getByRole('main', { name: `角色卡：${detailedCharacter.name}` })).toHaveClass('character-sheet-page')
    expect(screen.getByRole('banner', { name: '角色卡顶部栏' })).toHaveClass('character-sheet-header')
    expect(screen.getByRole('button', { name: /返回/ })).toHaveClass('character-sheet-back')
    expect(container.querySelector('.character-sheet-header-title')).toBeInTheDocument()
    expect(container.querySelector('.character-sheet-content')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: '角色身份' })).toHaveClass('character-sheet-identity-card')
    expect(container.querySelector('.character-sheet-identity-row')).toBeInTheDocument()
    expect(container.querySelector('.character-sheet-identity-body')).toBeInTheDocument()
    expect(container.querySelector('.character-sheet-name')).toHaveTextContent(characterFixture.name)
    expect(container.querySelector('.character-sheet-identity-meta')).toHaveTextContent('人类 · 战士 · 1 级')
    const stats = screen.getByRole('list', { name: '核心数值' })
    expect(stats).toHaveClass('character-sheet-core-grid')
    expect(within(stats).getAllByRole('listitem')).toHaveLength(4)
    const hpStat = within(stats).getByRole('listitem', { name: '生命值 4 / 12' })
    expect(hpStat).toHaveClass('character-sheet-stat-card-hp')
    expect(hpStat).toHaveAttribute('data-hp-tone', 'wounded')
    const hpMeter = within(stats).getByRole('meter', { name: '生命值比例' })
    expect(hpMeter).toHaveAttribute('aria-valuenow', '4')
    expect(hpMeter).toHaveAttribute('data-hp-tone', 'wounded')
    const hpMeterFill = hpMeter.querySelector('.character-sheet-hp-meter-fill')
    expect(hpMeterFill).toBeInTheDocument()
    expect(hpMeterFill).toHaveStyle({ '--character-sheet-hp-width': '33%' })
    expect(within(stats).getByRole('listitem', { name: '护甲等级 12' })).toHaveClass('character-sheet-stat-card-ac')
    expect(within(stats).getByRole('listitem', { name: '先攻 +2' })).toHaveClass('character-sheet-stat-card-initiative')
    expect(container.querySelector('.character-sheet-stat-separator')).toHaveTextContent('/')
    expect(container.querySelector('.character-sheet-section-title')).toHaveTextContent('能力值')
    const abilities = screen.getByRole('list', { name: '能力值列表' })
    expect(abilities).toHaveClass('character-sheet-ability-grid')
    expect(within(abilities).getAllByRole('listitem')).toHaveLength(6)
    expect(within(abilities).getByRole('listitem', { name: '力量 16 +3' })).toHaveClass('character-sheet-ability-card')
    expect(within(abilities).getByText('力量')).toHaveClass('character-sheet-ability-label')
    expect(within(abilities).getByText('16')).toHaveClass('character-sheet-ability-score')
    expect(within(abilities).getByText('-1')).toHaveClass('character-sheet-ability-mod', 'neg')
    const saves = screen.getByRole('list', { name: '豁免检定列表' })
    expect(saves).toHaveClass('character-sheet-check-list')
    expect(within(saves).getAllByRole('listitem')).toHaveLength(6)
    expect(within(saves).getByRole('listitem', { name: '力量 +5 熟练' })).toHaveAttribute('data-proficient', 'true')
    expect(within(saves).getByRole('listitem', { name: '敏捷 +2' })).toHaveAttribute('data-proficient', 'false')
    const skills = screen.getByRole('list', { name: '技能列表' })
    expect(skills).toHaveClass('character-sheet-skill-list')
    expect(within(skills).getAllByRole('listitem').length).toBeGreaterThan(10)
    const athletics = within(skills).getByRole('listitem', { name: '运动 STR +5 熟练' })
    expect(athletics).toHaveClass('character-sheet-skill-row')
    expect(within(athletics).getByText('(STR)')).toHaveClass('character-sheet-skill-ability')
    expect(container.querySelectorAll('.character-sheet-two-column-grid').length).toBeGreaterThanOrEqual(2)
    const features = screen.getByRole('list', { name: '职业特性列表' })
    expect(features).toHaveClass('character-sheet-feature-list')
    expect(within(features).getByRole('listitem', { name: '战斗风格 防御' })).toHaveAttribute('data-tone', 'red')
    expect(within(features).getByRole('listitem', { name: '专长 警觉' })).toHaveAttribute('data-tone', 'gold')
    expect(within(features).getByRole('listitem', { name: '子职业 斗士' })).toHaveAttribute('data-tone', 'arcane')
    expect(within(features).getByRole('listitem', { name: '施法类型 非施法者' })).toHaveAttribute('data-tone', 'blue')
    const languages = screen.getByRole('list', { name: '语言列表' })
    expect(languages).toHaveClass('character-sheet-proficiency-tag-list')
    expect(within(languages).getByRole('listitem', { name: '精灵语' })).toHaveClass('character-sheet-proficiency-tag')
    const tools = screen.getByRole('list', { name: '工具熟练列表' })
    expect(tools).toHaveClass('character-sheet-proficiency-tag-list')
    expect(within(tools).getByRole('listitem', { name: '盗贼工具' })).toHaveClass('character-sheet-proficiency-tag')
    const conditions = screen.getByRole('list', { name: '状态条件列表' })
    expect(conditions).toHaveClass('character-sheet-condition-list')
    expect(within(conditions).getByRole('listitem', { name: '中毒 (2轮)' })).toHaveClass('character-sheet-condition-tag')
    expect(within(conditions).getByRole('listitem', { name: '石皮术 (1 小时)' })).toHaveTextContent('石皮术 (1 小时)')
    expect(conditions).not.toHaveTextContent('[object Object]')
    expect(conditions).not.toHaveTextContent('private-source')
    expect(container.querySelector('.character-sheet-bottom-spacer')).toBeInTheDocument()

    cleanup()
  })

  it('renders a stable load-failure shell', async () => {
    charactersGetMock.mockRejectedValue(new Error('角色不存在'))
    render(
      <MemoryRouter initialEntries={['/character/missing']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    const shell = await screen.findByRole('main', { name: '角色卡加载失败' })
    expect(shell).toHaveClass('character-sheet-state-shell')
    expect(screen.getByRole('alert')).toHaveClass('character-sheet-state-error')
    expect(screen.getByRole('alert')).toHaveTextContent('角色不存在')
    expect(screen.getByRole('button', { name: /返回/ })).toHaveClass('character-sheet-state-back')

    cleanup()
  })

  it('refreshes sheet stats after equipping an item', async () => {
    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('测试战士')
    fireEvent.click(screen.getByRole('button', { name: '装备' }))

    await waitFor(() => {
      expect(equipItemMock).toHaveBeenCalledWith('char-1', 'Shield', 'shield', true)
      expect(screen.getByText('已装备 盾牌')).toBeInTheDocument()
      expect(screen.getAllByText('14').length).toBeGreaterThan(0)
    })

    cleanup()
  })

  it('refreshes sheet hit points after using a consumable', async () => {
    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('治疗药水')
    fireEvent.click(screen.getByRole('button', { name: '使用' }))

    await waitFor(() => {
      expect(useItemMock).toHaveBeenCalledWith('char-1', 'Healing Potion')
      expect(screen.getByText('治疗药水 恢复 5 HP')).toBeInTheDocument()
      expect(screen.getByText('9 / 12')).toBeInTheDocument()
    })

    cleanup()
  })

  it('submits selected level-up spell and cantrip choices', async () => {
    const wizard = {
      ...characterFixture,
      name: 'Spellbook Wizard',
      char_class: 'Wizard',
      level: 3,
      known_spells: ['Magic Missile'],
      cantrips: ['Fire Bolt', 'Mage Hand', 'Light'],
      prepared_spells: ['Magic Missile'],
      derived: {
        ...characterFixture.derived,
        spell_slots_max: { '1st': 4, '2nd': 2 },
      },
      spell_slots: { '1st': 2, '2nd': 1 },
    }
    const leveledWizard = {
      ...wizard,
      level: 4,
      known_spells: ['Magic Missile', 'Shield', 'Shatter'],
      cantrips: ['Fire Bolt', 'Mage Hand', 'Light', 'Ray of Frost'],
    }
    charactersGetMock.mockResolvedValue(wizard)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Wizard: 'spellbook' },
      class_spell_details: {
        Wizard: [
          { name: 'Magic Missile', level: 1 },
          { name: 'Shield', level: 1 },
          { name: 'Shatter', level: 2 },
          { name: 'Fireball', level: 3 },
        ],
      },
      class_cantrips: { Wizard: ['Fire Bolt', 'Mage Hand', 'Light', 'Ray of Frost'] },
    })
    levelUpMock.mockResolvedValue({
      character: leveledWizard,
      level_up_details: {
        learned_spells: ['Shield', 'Shatter'],
        learned_cantrips: ['Ray of Frost'],
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('Spellbook Wizard')
    const levelUpPanel = screen.getByRole('region', { name: '角色升级 3 级至 4 级' })
    expect(levelUpPanel).toHaveClass('character-sheet-level-up-panel')
    expect(levelUpPanel.querySelector('.character-sheet-level-up-header')).toHaveClass('has-progress')
    expect(within(levelUpPanel).getByText('3 级 → 4 级')).toHaveClass('character-sheet-level-up-level')
    expect(within(levelUpPanel).getByLabelText('3 级至 4 级')).toHaveTextContent('3 级 → 4 级')
    expect(within(levelUpPanel).getByText('法师 · 法术书')).toHaveClass('character-sheet-level-up-class')
    expect(within(levelUpPanel).getByRole('button', { name: '升级' })).toHaveClass('character-sheet-level-up-submit')
    const spellSlots = screen.getByRole('list', { name: '法术位列表' })
    expect(spellSlots).toHaveClass('character-sheet-spell-slot-grid')
    expect(within(spellSlots).getAllByRole('listitem')).toHaveLength(2)
    const firstLevelSlots = within(spellSlots).getByRole('listitem', { name: '1环法术位 2/4' })
    expect(firstLevelSlots).toHaveClass('character-sheet-spell-slot-card')
    expect(within(firstLevelSlots).getByText('1环')).toHaveClass('character-sheet-spell-slot-level')
    expect(within(firstLevelSlots).getByText('2/4')).toHaveClass('character-sheet-spell-slot-count')
    expect(firstLevelSlots.querySelectorAll('.character-sheet-spell-slot-pip.filled')).toHaveLength(2)
    expect(firstLevelSlots.querySelectorAll('.character-sheet-spell-slot-pip')).toHaveLength(4)
    expect(within(spellSlots).getByRole('listitem', { name: '2环法术位 1/2' })).toHaveClass('character-sheet-spell-slot-card')
    const cantrips = screen.getByRole('list', { name: '戏法列表' })
    expect(cantrips).toHaveClass('character-sheet-spell-tag-list')
    expect(within(cantrips).getByRole('listitem', { name: 'Fire Bolt' })).toHaveClass('character-sheet-spell-tag-cantrip')
    const preparedSpells = screen.getByRole('list', { name: '已准备法术列表' })
    expect(within(preparedSpells).getByRole('listitem', { name: 'Magic Missile' })).toHaveClass('character-sheet-spell-tag-prepared')
    const knownSpells = screen.getByRole('list', { name: '已知法术列表' })
    expect(within(knownSpells).getByRole('listitem', { name: 'Magic Missile' })).toHaveClass('character-sheet-spell-tag-known')
    expect(screen.queryByLabelText('习得 Fireball')).not.toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('提高智力'))
    fireEvent.click(screen.getByLabelText('提高智力'))
    fireEvent.click(screen.getByLabelText('习得 Shield'))
    fireEvent.click(screen.getByLabelText('习得 Shatter'))
    fireEvent.click(screen.getByLabelText('习得戏法 Ray of Frost'))
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        ability_score_increases: { int: 2 },
        learned_spells: ['Shield', 'Shatter'],
        learned_cantrips: ['Ray of Frost'],
      })
      const status = screen.getByRole('status')
      expect(status).toHaveTextContent('升级完成')
      expect(status).toHaveClass('character-sheet-level-up-status')
    })

    cleanup()
  })

  it('submits known-spell replacement choices during level up', async () => {
    const warlock = {
      ...characterFixture,
      name: 'Pact Warlock',
      char_class: 'Warlock',
      level: 9,
      known_spells: ['Hellish Rebuke'],
      prepared_spells: ['Hellish Rebuke'],
      cantrips: ['Eldritch Blast'],
      derived: {
        ...characterFixture.derived,
        spell_slots_max: { '5th': 2 },
      },
      spell_slots: { '5th': 1 },
    }
    charactersGetMock.mockResolvedValue(warlock)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Warlock: 'known' },
      class_spell_details: {
        Warlock: [
          { name: 'Hellish Rebuke', level: 1 },
          { name: 'Hex', level: 1 },
        ],
      },
      class_cantrips: { Warlock: ['Eldritch Blast'] },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...warlock,
        level: 10,
        known_spells: ['Hex'],
        prepared_spells: ['Hex'],
      },
      level_up_details: {
        spell_replacements: [{ old_spell: 'Hellish Rebuke', new_spell: 'Hex' }],
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('Pact Warlock')
    const replacementOld = screen.getByLabelText('替换已知法术')
    const replacementNew = screen.getByLabelText('替换后的法术')
    const replacementGrid = replacementOld.closest('.character-sheet-level-up-replacement-grid')
    expect(replacementGrid).toBeInTheDocument()
    expect(replacementOld).toHaveClass('character-sheet-level-up-select')
    expect(replacementNew).toHaveClass('character-sheet-level-up-select')
    expect(replacementOld.closest('.character-sheet-level-up-replacement-label')).toBeInTheDocument()
    expect(replacementNew.closest('.character-sheet-level-up-replacement-label')).toBeInTheDocument()
    expect(replacementNew).toBeDisabled()
    fireEvent.change(replacementOld, {
      target: { value: 'Hellish Rebuke' },
    })
    expect(replacementNew).not.toBeDisabled()
    expect(screen.getByRole('button', { name: '升级' })).toBeDisabled()
    fireEvent.change(replacementNew, {
      target: { value: 'Hex' },
    })
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        spell_replacements: [{ old_spell: 'Hellish Rebuke', new_spell: 'Hex' }],
      })
    })

    cleanup()
  })

  it('does not submit a replacement spell that is also learned during level up', async () => {
    const warlock = {
      ...characterFixture,
      name: 'Growing Warlock',
      char_class: 'Warlock',
      level: 10,
      known_spells: ['Hellish Rebuke'],
      prepared_spells: ['Hellish Rebuke'],
      cantrips: ['Eldritch Blast'],
      derived: {
        ...characterFixture.derived,
        spell_slots_max: { '5th': 2 },
      },
      spell_slots: { '5th': 1 },
    }
    charactersGetMock.mockResolvedValue(warlock)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Warlock: 'known' },
      class_spell_details: {
        Warlock: [
          { name: 'Hellish Rebuke', level: 1 },
          { name: 'Hex', level: 1 },
        ],
      },
      class_cantrips: { Warlock: ['Eldritch Blast'] },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...warlock,
        level: 11,
        known_spells: ['Hellish Rebuke', 'Hex'],
        prepared_spells: ['Hellish Rebuke', 'Hex'],
      },
      level_up_details: {
        learned_spells: ['Hex'],
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('Growing Warlock')
    fireEvent.change(screen.getByLabelText('替换已知法术'), {
      target: { value: 'Hellish Rebuke' },
    })
    fireEvent.change(screen.getByLabelText('替换后的法术'), {
      target: { value: 'Hex' },
    })
    fireEvent.click(screen.getByLabelText('习得 Hex'))
    expect(screen.getByRole('button', { name: '升级' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('替换已知法术'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        learned_spells: ['Hex'],
      })
    })

    cleanup()
  })

  it('submits subclass expanded spell choices during level up', async () => {
    const warlock = {
      ...characterFixture,
      name: 'Fiend Warlock',
      char_class: 'Warlock',
      subclass: 'Fiend',
      level: 2,
      known_spells: ['Hellish Rebuke', 'Hex', 'Armor of Agathys'],
      prepared_spells: ['Hellish Rebuke', 'Hex', 'Armor of Agathys'],
      cantrips: ['Eldritch Blast'],
      derived: {
        ...characterFixture.derived,
        spell_slots_max: { '1st': 2 },
      },
      spell_slots: { '1st': 1 },
    }
    charactersGetMock.mockResolvedValue(warlock)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Warlock: 'known' },
      class_spell_details: {
        Warlock: [
          { name: 'Hellish Rebuke', level: 1 },
          { name: 'Hex', level: 1 },
          { name: 'Armor of Agathys', level: 1 },
        ],
      },
      subclass_bonus_spell_details: {
        Fiend: {
          1: [
            { name: 'Burning Hands', level: 1 },
            { name: 'Command', level: 1 },
          ],
        },
      },
      class_cantrips: { Warlock: ['Eldritch Blast'] },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...warlock,
        level: 3,
        known_spells: [...warlock.known_spells, 'Command'],
        prepared_spells: [...warlock.known_spells, 'Command'],
      },
      level_up_details: {
        learned_spells: ['Command'],
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('Fiend Warlock')
    fireEvent.click(screen.getByLabelText('习得 Command'))
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        learned_spells: ['Command'],
      })
    })

    cleanup()
  })

  it('submits ability score increases during level up', async () => {
    const fighter = {
      ...characterFixture,
      level: 3,
      ability_scores: { str: 16, dex: 14, con: 15, int: 10, wis: 12, cha: 8 },
    }
    charactersGetMock.mockResolvedValue(fighter)
    levelUpMock.mockResolvedValue({
      character: {
        ...fighter,
        level: 4,
        ability_scores: { ...fighter.ability_scores, str: 17, con: 16 },
      },
      level_up_details: {
        ability_score_increases: { str: 1, con: 1 },
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText(fighter.name)
    const asiGrid = screen.getByRole('list', { name: '属性值提升 0/2' })
    expect(asiGrid).toHaveClass('character-sheet-level-up-asi-grid')
    expect(within(asiGrid).getAllByRole('listitem')).toHaveLength(6)
    const strCard = within(asiGrid).getByRole('listitem', { name: '力量 16 至 16，已分配 0' })
    expect(strCard).toHaveClass('character-sheet-level-up-asi-card')
    expect(within(strCard).getByText('力量')).toHaveClass('character-sheet-level-up-asi-label')
    expect(within(strCard).getByText('16 → 16')).toHaveClass('character-sheet-level-up-asi-projection')
    expect(within(strCard).getByText('0')).toHaveClass('character-sheet-level-up-asi-count')
    const increaseStr = within(strCard).getByLabelText('提高力量')
    expect(increaseStr).toHaveClass('character-sheet-level-up-asi-stepper')
    expect(within(strCard).getByLabelText('减少力量')).toBeDisabled()
    fireEvent.click(increaseStr)
    expect(within(strCard).getByText('1')).toHaveClass('character-sheet-level-up-asi-count')
    const conCard = within(asiGrid).getByRole('listitem', { name: '体质 15 至 15，已分配 0' })
    fireEvent.click(within(conCard).getByLabelText('提高体质'))
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        ability_score_increases: { str: 1, con: 1 },
      })
    })

    cleanup()
  })

  it('submits feat choice instead of ability score increases during level up', async () => {
    const fighter = {
      ...characterFixture,
      level: 3,
      feats: [{ name: 'Alert' }],
    }
    charactersGetMock.mockResolvedValue(fighter)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Fighter: null },
      class_spell_details: {},
      class_cantrips: {},
      feats: {
        Alert: { desc: '+5 initiative' },
        'Ritual Caster': { prereq: 'Intelligence or Wisdom 13', desc: 'Cast rituals' },
        Tough: { desc: '+2 HP per level' },
      },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...fighter,
        level: 4,
        feats: [...fighter.feats, { name: 'Tough' }],
      },
      level_up_details: {
        feat_choice: { name: 'Tough' },
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText(fighter.name)
    expect(screen.getByRole('option', {
      name: /Ritual Caster.*Requires INT or WIS 13/,
    })).toBeDisabled()
    const featSelect = screen.getByLabelText('选择专长')
    expect(featSelect).toHaveClass('character-sheet-level-up-select')
    expect(featSelect.closest('.character-sheet-level-up-feat-field')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('提高力量'))
    fireEvent.change(featSelect, {
      target: { value: 'Tough' },
    })
    expect(screen.getByText('+2 HP per level')).toHaveClass('character-sheet-level-up-feat-note-desc')
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        feat_choice: { name: 'Tough' },
      })
    })

    cleanup()
  })

  it('submits Resilient feat ability choice during level up', async () => {
    const fighter = {
      ...characterFixture,
      level: 3,
      feats: [],
    }
    charactersGetMock.mockResolvedValue(fighter)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Fighter: null },
      class_spell_details: {},
      class_cantrips: {},
      feats: {
        Resilient: { prereq: 'Choose one ability', desc: 'Ability +1 and save proficiency' },
      },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...fighter,
        level: 4,
        ability_scores: { ...fighter.ability_scores, dex: 15 },
        proficient_saves: [...fighter.proficient_saves, 'dex'],
        feats: [{ name: 'Resilient', ability: 'dex' }],
      },
      level_up_details: {
        feat_choice: { name: 'Resilient', ability: 'dex' },
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText(fighter.name)
    fireEvent.change(screen.getByLabelText('选择专长'), {
      target: { value: 'Resilient' },
    })
    expect(screen.getByText('先决条件：Choose one ability')).toHaveClass('character-sheet-level-up-feat-note-prereq')
    expect(screen.getByText('Ability +1 and save proficiency')).toHaveClass('character-sheet-level-up-feat-note-desc')
    const featAbilitySelect = screen.getByLabelText('专长关联属性')
    expect(featAbilitySelect).toHaveClass('character-sheet-level-up-select')
    expect(featAbilitySelect.closest('.character-sheet-level-up-feat-ability-label')).toBeInTheDocument()
    fireEvent.change(featAbilitySelect, {
      target: { value: 'dex' },
    })
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        feat_choice: { name: 'Resilient', ability: 'dex' },
      })
    })

    cleanup()
  })

  it('submits Magic Initiate feat spell choices during level up', async () => {
    const fighter = {
      ...characterFixture,
      level: 3,
      feats: [],
    }
    charactersGetMock.mockResolvedValue(fighter)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Fighter: null },
      class_spell_details: {},
      class_cantrips: {},
      feats: {
        'Magic Initiate': { desc: 'Learn limited magic' },
      },
      magic_initiate_spell_options: {
        Wizard: {
          cantrips: [
            { name: 'Mage Hand', name_en: 'Mage Hand' },
            { name: 'Light', name_en: 'Light' },
          ],
          spells: [
            { name: 'Shield', name_en: 'Shield' },
          ],
        },
      },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...fighter,
        level: 4,
        feats: [{
          name: 'Magic Initiate',
          spellcasting_class: 'Wizard',
          cantrips: ['Mage Hand', 'Light'],
          spell: 'Shield',
        }],
      },
      level_up_details: {
        feat_choice: {
          name: 'Magic Initiate',
          spellcasting_class: 'Wizard',
          cantrips: ['Mage Hand', 'Light'],
          spell: 'Shield',
        },
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText(fighter.name)
    fireEvent.change(screen.getByLabelText('选择专长'), {
      target: { value: 'Magic Initiate' },
    })
    expect(screen.getByRole('button', { name: '升级' })).toBeDisabled()
    expect(screen.getByRole('group', { name: 'Magic Initiate choices' })).toHaveClass(
      'magic-initiate-choice-fields',
    )
    const magicClassSelect = screen.getByLabelText('Magic Initiate class')
    const magicSpellSelect = screen.getByLabelText('Magic Initiate spell')
    expect(magicClassSelect).toHaveClass(
      'magic-initiate-choice-select',
      'character-sheet-level-up-select',
    )
    expect(magicClassSelect).not.toHaveAttribute('style')
    expect(magicSpellSelect).toHaveClass(
      'magic-initiate-choice-select',
      'character-sheet-level-up-select',
    )
    expect(magicSpellSelect).not.toHaveAttribute('style')
    expect(screen.getByText('Choose two cantrips')).toHaveClass(
      'character-sheet-level-up-magic-initiate-error',
    )
    fireEvent.click(screen.getByLabelText('Magic Initiate cantrip Mage Hand'))
    fireEvent.click(screen.getByLabelText('Magic Initiate cantrip Light'))
    fireEvent.change(magicSpellSelect, {
      target: { value: 'Shield' },
    })
    fireEvent.click(screen.getByRole('button', { name: '升级' }))

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        feat_choice: {
          name: 'Magic Initiate',
          spellcasting_class: 'Wizard',
          cantrips: ['Mage Hand', 'Light'],
          spell: 'Shield',
        },
      })
    })

    cleanup()
  })

  it('submits subclass, fighting style, and maneuver choices during level up', async () => {
    const fighter = {
      ...characterFixture,
      level: 2,
      subclass: '',
      fighting_style: '',
      class_resources: { second_wind_used: true, action_surge_used: true },
    }
    charactersGetMock.mockResolvedValue(fighter)
    charactersOptionsMock.mockResolvedValue({
      spell_preparation_type: { Fighter: null },
      class_spell_details: {},
      class_cantrips: {},
      subclass_unlock_levels: { Fighter: 3 },
      subclass_options: {
        Fighter: [
          'Champion',
          {
            name: 'Battle Master',
            desc: 'Battle Master turns superiority dice into tactical techniques.',
          },
        ],
      },
      fighting_styles: {
        Defense: { desc: 'AC +1 while wearing armor.' },
        Dueling: { desc: 'Damage +2' },
      },
      fighting_style_classes: {
        Fighter: { level: 1, styles: ['Defense', 'Dueling'] },
      },
      maneuvers: {
        precision: { name: 'Precision Attack', desc: 'Add superiority die to an attack roll.' },
        trip: { name: 'Trip Attack', desc: 'Knock a target prone after a weapon hit.' },
        disarm: { name: 'Disarming Attack', desc: 'Force a target to drop one held item.' },
        riposte: { name: 'Riposte' },
      },
      battle_master_maneuvers_known_by_level: { 3: 3, 7: 5 },
      subclass_feature_choices: { Fighter: { 'Battle Master': {
        student_of_war_tool: { level: 3, label: '战争学徒：工匠工具熟练', default: 'smith',
          options: [{ id: 'smith', label: '铁匠工具' }, { id: 'weaver', label: '织布工具' }] },
      } } },
    })
    levelUpMock.mockResolvedValue({
      character: {
        ...fighter,
        level: 3,
        subclass: 'Battle Master',
        fighting_style: 'Defense',
        class_resources: {
          ...fighter.class_resources,
          superiority_dice_remaining: 4,
          maneuvers_known: ['precision', 'trip', 'disarm'],
        },
      },
      level_up_details: {
        subclass: 'Battle Master',
        fighting_style: 'Defense',
        maneuver_choices: ['precision', 'trip', 'disarm'],
      },
    })

    render(
      <MemoryRouter initialEntries={['/character/char-1?sessionId=sess-1']}>
        <Routes>
          <Route path="/character/:characterId" element={<CharacterSheet />} />
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText(fighter.name)
    const levelUpButton = screen.getByRole('button', { name: '升级' })
    expect(levelUpButton).toBeDisabled()
    const subclassSelect = screen.getByLabelText('选择子职业')
    const fightingStyleSelect = screen.getByLabelText('选择战斗风格')
    expect(subclassSelect).toHaveClass('character-sheet-level-up-select')
    expect(fightingStyleSelect).toHaveClass('character-sheet-level-up-select')
    expect(subclassSelect.closest('.character-sheet-level-up-field')).toBeInTheDocument()
    expect(fightingStyleSelect.closest('.character-sheet-level-up-field')).toBeInTheDocument()

    fireEvent.change(subclassSelect, {
      target: { value: 'Battle Master' },
    })
    expect(screen.getByText('Battle Master turns superiority dice into tactical techniques.')).toHaveClass('character-sheet-level-up-option-detail')
    fireEvent.change(screen.getByLabelText('战争学徒：工匠工具熟练'), { target: { value: 'weaver' } })
    expect(await screen.findByText('Add superiority die to an attack roll.')).toHaveClass('character-sheet-level-up-choice-description')
    const maneuvers = screen.getByRole('list', { name: '战技 0/3' })
    expect(maneuvers).toHaveClass('character-sheet-level-up-choice-list')
    expect(within(maneuvers).getAllByRole('listitem')).toHaveLength(4)
    const precision = within(maneuvers).getByRole('listitem', { name: /Precision Attack/ })
    expect(precision).toHaveClass('character-sheet-level-up-choice', 'has-description')
    expect(precision).toHaveAttribute('data-selected', 'false')
    fireEvent.change(fightingStyleSelect, {
      target: { value: 'Defense' },
    })
    expect(screen.getByText('AC +1 while wearing armor.')).toHaveClass('character-sheet-level-up-option-detail')
    fireEvent.click(await screen.findByLabelText('习得战技 Precision Attack'))
    expect(precision).toHaveAttribute('data-selected', 'true')
    fireEvent.click(screen.getByLabelText('习得战技 Trip Attack'))
    fireEvent.click(screen.getByLabelText('习得战技 Disarming Attack'))
    expect(levelUpButton).not.toBeDisabled()
    fireEvent.click(levelUpButton)

    await waitFor(() => {
      expect(levelUpMock).toHaveBeenCalledWith('char-1', {
        expected_level: expect.any(Number),
        use_average_hp: true,
        subclass_choice: 'Battle Master',
        fighting_style_choice: 'Defense',
        maneuver_choices: ['precision', 'trip', 'disarm'],
        feature_choices: { student_of_war_tool: 'weaver' },
      })
    })

    cleanup()
  })

  it('submits two new maneuvers and one optional replacement at level seven', async () => {
    const fighter = { ...characterFixture, level: 6, subclass: 'Battle Master', fighting_style: 'Defense',
      class_resources: { maneuvers_known: ['precision', 'trip', 'disarm'] } }
    charactersGetMock.mockResolvedValue(fighter)
    charactersOptionsMock.mockResolvedValue({ maneuvers: Object.fromEntries(
      ['precision', 'trip', 'disarm', 'rally', 'lunging', 'feinting'].map(id => [id, { name: id }])) })
    levelUpMock.mockResolvedValue({ character: { ...fighter, level: 7 }, level_up_details: {} })
    render(<MemoryRouter initialEntries={['/character/char-1']}><Routes>
      <Route path="/character/:characterId" element={<CharacterSheet />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByLabelText('习得战技 rally'))
    fireEvent.click(screen.getByLabelText('习得战技 lunging'))
    fireEvent.change(screen.getByLabelText('替换的旧战技'), { target: { value: 'trip' } })
    expect(screen.getByRole('button', { name: '升级' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('替换的新战技'), { target: { value: 'feinting' } })
    expect(within(screen.getByLabelText('替换的新战技')).queryByRole('option', { name: 'rally' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '升级' }))
    await waitFor(() => expect(levelUpMock).toHaveBeenCalledWith('char-1', expect.objectContaining({
      maneuver_choices: ['rally', 'lunging'], maneuver_replacement: { old_maneuver: 'trip', new_maneuver: 'feinting' },
    })))
    cleanup()
  })
})
