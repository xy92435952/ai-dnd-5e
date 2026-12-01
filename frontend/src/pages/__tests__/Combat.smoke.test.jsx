/**
 * Combat 渲染冒烟测试：覆盖“首次 loading -> 战斗数据返回”这一跳。
 *
 * 这类场景能抓出条件 return 后再调用 hook 的问题；build 不会发现，
 * 但 React 运行时会报 hook 顺序变化并导致页面不可用。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, cleanup, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const {
  combatFixture,
  sessionFixture,
  getCombatMock,
  getSessionMock,
  setControllerMock,
  getSpellsMock,
  getSkillBarMock,
  spellRollMock,
  spellConfirmMock,
  spellConsentMock,
  roomsGetMock,
  attackRollMock,
  maneuverMock,
  damageRollMock,
  moveMock,
  grappleShoveMock,
  readyActionMock,
  combatActionMock,
  useReactionMock,
  endTurnMock,
  inspectEnemyMock,
  endCombatMock,
  endConcentrationMock,
  aiTurnMock,
  recoverThrownWeaponsMock,
  useItemMock,
  rollDice3DMock,
  wsConnectedMock,
  wsSendMock,
  wsEvents,
} = vi.hoisted(() => ({
  combatFixture: {
    combat_id: 'battle-1',
    round_number: 2,
    current_turn_index: 0,
    turn_order: [
      { character_id: 'char-1', name: 'Tester', is_player: true, initiative: 15 },
      { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
    ],
    entities: {
      'char-1': {
        id: 'char-1',
        name: 'Tester',
        is_enemy: false,
        hp_current: 12,
        hp_max: 12,
        ac: 14,
        char_class: 'Wizard',
      },
      'enemy-1': {
        id: 'enemy-1',
        name: '训练假人',
        is_enemy: true,
        hp_current: 7,
        hp_max: 7,
        ac: 10,
      },
    },
    entity_positions: {
      'char-1': { x: 5, y: 5 },
      'enemy-1': { x: 7, y: 5 },
    },
    turn_states: {
      'char-1': {
        action_used: false,
        bonus_action_used: false,
        reaction_used: false,
        movement_used: 0,
        movement_max: 6,
      },
    },
    grid_data: {},
  },
  sessionFixture: {
    session_id: 'sess-1',
    player: {
      id: 'char-1',
      name: 'Tester',
      char_class: 'Wizard',
      level: 3,
      hp_current: 12,
      equipment: {
        gear: [
          { name: 'Healing Potion', zh: '治疗药水', consumable: true, cost: 50 },
        ],
      },
      spell_slots: { '1st': 2 },
      known_spells: ['Magic Missile'],
      cantrips: ['Fire Bolt'],
      derived: {
        hp_max: 12,
        ac: 14,
        initiative: 2,
        spell_save_dc: 13,
        spell_slots_max: { '1st': 2 },
      },
    },
    logs: [],
  },
  getCombatMock: vi.fn(),
  getSessionMock: vi.fn(),
  setControllerMock: vi.fn(),
  getSpellsMock: vi.fn(),
  getSkillBarMock: vi.fn(),
  spellRollMock: vi.fn(),
  spellConfirmMock: vi.fn(),
  spellConsentMock: vi.fn(),
  roomsGetMock: vi.fn(),
  attackRollMock: vi.fn(),
  maneuverMock: vi.fn(),
  damageRollMock: vi.fn(),
  moveMock: vi.fn(),
  readyActionMock: vi.fn(),
  combatActionMock: vi.fn(),
  useReactionMock: vi.fn(),
  endTurnMock: vi.fn(),
  inspectEnemyMock: vi.fn(),
  endCombatMock: vi.fn(),
  endConcentrationMock: vi.fn(),
  aiTurnMock: vi.fn(),
  recoverThrownWeaponsMock: vi.fn(),
  useItemMock: vi.fn(),
  rollDice3DMock: vi.fn(),
  wsConnectedMock: vi.fn(),
  wsSendMock: vi.fn(),
  grappleShoveMock: vi.fn(),
  wsEvents: { current: null },
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    narrativeCantripView: vi.fn().mockResolvedValue({ spells: [], observed_images: [] }),
    pendingNarrativeCantrip: vi.fn().mockReturnValue(false),
    longCastingView: vi.fn().mockResolvedValue({ known: false, casting: null }),
    getCombat: getCombatMock,
    getSession: getSessionMock,
    setCharacterController: setControllerMock,
    getSpells: getSpellsMock,
    getSkillBar: getSkillBarMock,
    spellRoll: spellRollMock,
    spellConfirm: spellConfirmMock,
    spellConsent: spellConsentMock,
    predict: vi.fn().mockResolvedValue(null),
    endCombat: endCombatMock,
    endConcentration: endConcentrationMock,
    aiTurn: aiTurnMock,
    recoverThrownWeapons: recoverThrownWeaponsMock,
    endTurn: endTurnMock,
    inspectEnemy: inspectEnemyMock,
    attackRoll: attackRollMock,
    maneuver: maneuverMock,
    damageRoll: damageRollMock,
    move: moveMock,
    grappleShove: grappleShoveMock,
    readyAction: readyActionMock,
    combatAction: combatActionMock,
    useReaction: useReactionMock,
  },
  charactersApi: {
    useItem: useItemMock,
  },
  roomsApi: {
    get: roomsGetMock,
  },
}))

vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: (_sessionId, onEvent) => {
    wsEvents.current = onEvent
    return { connected: wsConnectedMock(), send: wsSendMock }
  },
}))

vi.mock('../../components/DiceRollerOverlay', () => ({
  default: () => null,
}))

vi.mock('../../utils/diceRoller', () => ({
  rollDice3D: rollDice3DMock,
}))

vi.mock('../../juice', () => ({
  JuiceAudio: {
    turn: vi.fn(),
    crit: vi.fn(),
    miss: vi.fn(),
    hit: vi.fn(),
    hover: vi.fn(),
    click: vi.fn(),
  },
  shake: vi.fn(),
}))

import Combat from '../Combat'
import { setUser } from '../../hooks/useUser'

describe('Combat render smoke', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    aiTurnMock.mockReset()
    useReactionMock.mockReset()
    maneuverMock.mockReset()
    rollDice3DMock.mockReset()
    wsEvents.current = null
    wsConnectedMock.mockReturnValue(false)
    wsSendMock.mockReturnValue(false)
    getCombatMock.mockResolvedValue(combatFixture)
    readyActionMock.mockResolvedValue({})
    getSessionMock.mockResolvedValue(sessionFixture)
    getSpellsMock.mockResolvedValue([])
    getSkillBarMock.mockResolvedValue({ bar: [] })
    roomsGetMock.mockRejectedValue(new Error('not multiplayer'))
    endTurnMock.mockResolvedValue({})
    inspectEnemyMock.mockResolvedValue({})
    endCombatMock.mockResolvedValue({})
    recoverThrownWeaponsMock.mockResolvedValue({ recovered: [] })
    useReactionMock.mockResolvedValue({})
    rollDice3DMock.mockResolvedValue({ total: 10, rolls: [10] })
    attackRollMock.mockResolvedValue({
      d20: 10,
      attack_bonus: 5,
      attack_total: 15,
      target_ac: 10,
      hit: true,
      is_crit: false,
      is_fumble: false,
      target_name: '训练假人',
      attacker_name: 'Guest Hero',
      attacks_made: 1,
      attacks_max: 1,
      damage_dice: '1d8',
      pending_attack_id: 'pa-1',
      weapon_resource: {
        weapon: 'Longbow',
        resource_type: 'ammunition',
        consumed: true,
        ammo_remaining: 19,
      },
      turn_state: { action_used: true, attacks_made: 1, attacks_max: 1 },
    })
    damageRollMock.mockResolvedValue({
      target_id: 'enemy-1',
      target_new_hp: 2,
      damage_total: 5,
      total_damage: 5,
      narration: 'Guest Hero 命中训练假人',
      turn_state: { action_used: true, attacks_made: 1, attacks_max: 1 },
      combat_over: false,
    })
    moveMock.mockResolvedValue({
      entity_positions: combatFixture.entity_positions,
      turn_state: { movement_used: 1, movement_max: 6 },
    })
    combatActionMock.mockResolvedValue({
      action: 'help',
      turn_state: { action_used: true, movement_used: 0, movement_max: 6 },
    })
    useItemMock.mockResolvedValue({
      item: 'Healing Potion',
      heal_amount: 5,
      hp_after: 12,
      equipment: { gear: [] },
      turn_state: {
        action_used: true,
        bonus_action_used: false,
        reaction_used: false,
        movement_used: 0,
        movement_max: 6,
      },
    })
  })

  afterEach(() => {
    localStorage.removeItem('user')
    sessionStorage.clear()
    cleanup()
  })

  it('keeps the original AI recovery visible after combat ended and returns only after confirmation', async () => {
    localStorage.setItem('user', JSON.stringify({ user_id: 'host-user' }))
    const key = 'ai-turn-command:host-user:sess-1'
    sessionStorage.setItem(key, JSON.stringify({ combat_id: 'battle-1', expected_turn_token: '2:1:enemy-1' }))
    getCombatMock.mockRejectedValue(Object.assign(new Error('当前没有进行中的战斗'), { status: 404 }))
    getSessionMock.mockResolvedValue({ ...sessionFixture, combat_active: false })
    aiTurnMock.mockResolvedValue({ combat_over: true, outcome: 'victory', narration: '守卫击倒最后的敌人。' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
      <Route path="/adventure/:sessionId" element={<p>已经返回冒险</p>} />
    </Routes></MemoryRouter>)
    const confirm = await screen.findByRole('button', { name: '确认上次AI行动' })
    expect(await screen.findByRole('button', { name: '返回冒险' })).toBeDisabled()
    expect(aiTurnMock).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await screen.findByText(/守卫击倒最后的敌人/)
    expect(aiTurnMock).toHaveBeenCalledExactlyOnceWith('sess-1', '2:1:enemy-1', 'battle-1')
    expect(sessionStorage.getItem(key)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '返回冒险' }))
    expect(await screen.findByText('已经返回冒险')).toBeInTheDocument()
  })

  it('acknowledges an advanced AI turn before scheduling the next AI with its fresh token', async () => {
    localStorage.setItem('user', JSON.stringify({ user_id: 'host-user' }))
    const key = 'ai-turn-command:host-user:sess-1'
    sessionStorage.setItem(key, JSON.stringify({ combat_id: 'battle-1', expected_turn_token: '1:1:enemy-1' }))
    getCombatMock.mockResolvedValue({ ...combatFixture, current_turn_index: 1 })
    aiTurnMock.mockRejectedValueOnce(Object.assign(new Error('AI turn token is stale'), { status: 409 }))
      .mockImplementationOnce(async () => {
        getCombatMock.mockResolvedValue({ ...combatFixture, round_number: 3 })
        return { combat_over: false, round_number: 3, next_turn_index: 0, actor_id: 'enemy-1',
          actor_name: '训练假人', narration: '敌人完成下一回合。' }
      })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const confirm = await screen.findByRole('button', { name: '确认上次AI行动' })
    expect(aiTurnMock).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await screen.findByText(/已读取最新进度/)
    await waitFor(() => expect(aiTurnMock).toHaveBeenCalledTimes(2), { timeout: 4000 })
    expect(aiTurnMock).toHaveBeenNthCalledWith(1, 'sess-1', '1:1:enemy-1', 'battle-1')
    expect(aiTurnMock).toHaveBeenNthCalledWith(2, 'sess-1', '2:1:enemy-1', 'battle-1')
    await waitFor(() => expect(sessionStorage.getItem(key)).toBeNull())
  })

  it.each([false, true])('confirms the original AI action before opening its saved Counterspell choice (Subtle %s)', async subtle => {
    localStorage.setItem('user', JSON.stringify({ user_id: 'host-user' }))
    const key = 'ai-turn-command:host-user:sess-1'
    const intent = { combat_id: 'battle-1', expected_turn_token: '2:1:enemy-1' }
    sessionStorage.setItem(key, JSON.stringify(intent))
    const prompt = { trigger: 'spell_cast', pending_reaction_id: 'ready-ward-counter',
      combat_id: intent.combat_id, caster_id: 'enemy-1', reactor_character_id: 'char-1',
      spell_name: '护盾术', spell_level: 1, can_react: true, ready_enemy_weapon_shield_counterspell: true,
      options: [
        { type: 'counterspell', label: '反制法术（3环）', spell_slot_level: 3, target_id: 'enemy-1' },
        { type: 'counterspell', label: '精妙反制法术（3环）', spell_slot_level: 3, target_id: 'enemy-1', metamagic: 'subtle' },
      ] }
    getCombatMock.mockResolvedValue({ ...combatFixture, current_turn_index: 1, reaction_pending: true,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], pending_spell_reaction: prompt } } })
    let finishAiReplay
    aiTurnMock.mockImplementationOnce(() => new Promise(resolve => { finishAiReplay = resolve }))
    useReactionMock.mockImplementationOnce(async () => {
      getCombatMock.mockResolvedValue(combatFixture)
      return { reaction_resolved: true, pending_movement: false, pending_counterspell: false, reaction_prompt: null }
    })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)

    const confirm = await screen.findByRole('button', { name: '确认上次AI行动' })
    expect(screen.queryByRole('dialog', { name: '反应触发' })).not.toBeInTheDocument()
    expect(aiTurnMock).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await waitFor(() => expect(aiTurnMock).toHaveBeenCalledExactlyOnceWith('sess-1', intent.expected_turn_token, intent.combat_id))
    expect(screen.queryByRole('dialog', { name: '反应触发' })).not.toBeInTheDocument()
    expect(useReactionMock).not.toHaveBeenCalled()
    await act(async () => finishAiReplay({ pending_movement: true, pending_counterspell: true, reaction_prompt: prompt }))

    const dialog = await screen.findByRole('dialog', { name: '反应触发' })
    expect(sessionStorage.getItem(key)).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: subtle ? '精妙反制法术（3环）' : '反制法术（3环）' }))
    await waitFor(() => expect(useReactionMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'counterspell', 'enemy-1', 'char-1',
      { pendingReactionId: prompt.pending_reaction_id, combatId: intent.combat_id, spellSlotLevel: 3,
        ...(subtle ? { metamagic: 'subtle' } : {}) }))
    await waitFor(() => expect(dialog).not.toBeInTheDocument())
  })

  it('restores a paid next-ray choice after Counterspell and submits stop through the page', async () => {
    const prompt = { trigger: 'ray_target_choice', pending_reaction_id: 'ray-after-counter',
      reactor_character_id: 'char-1', reactor_name: 'Tester', can_react: true,
      ray_progress: { current: 2, total: 3 }, context: '选择第二束目标；原法术已经支付。', options: [] }
    getCombatMock.mockResolvedValue({ ...combatFixture, reaction_pending: true, turn_states: {
      'char-1': { action_used: true, reaction_used: true, pending_spell: { pending_spell_id: 'paid-rays' },
        pending_attack_reaction: prompt },
    } })
    useReactionMock.mockImplementationOnce(async () => {
      getCombatMock.mockResolvedValue({ ...combatFixture, turn_states: {
        'char-1': { action_used: true, reaction_used: true },
      } })
      return { reaction_resolved: true, pending_save: false, reaction_prompt: null }
    })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '停止剩余射线（不退还法术位）' }))
    await waitFor(() => expect(useReactionMock).toHaveBeenCalledTimes(1))
    expect(useReactionMock.mock.calls[0]).toEqual(expect.arrayContaining([
      'sess-1', 'decline', 'char-1', expect.objectContaining({ pendingReactionId: 'ray-after-counter' }),
    ]))
    await waitFor(() => expect(screen.queryByRole('button', { name: '停止剩余射线（不退还法术位）' })).not.toBeInTheDocument())
  })

  it('opens battle maneuvers from the HUD and commands the selected companion', async () => {
    const ally = { id: 'ally', name: '烈焰骑士', hp_current: 20, hp_max: 20 }
    getSessionMock.mockResolvedValue({ ...sessionFixture, companions: [ally], player: {
      ...sessionFixture.player, char_class: 'Fighter', subclass: 'Battle Master', level: 10,
      class_resources: { superiority_dice_remaining: 4, maneuvers_known: ['commanders', 'riposte'] },
    } })
    getCombatMock.mockResolvedValue({ ...combatFixture, entities: { ...combatFixture.entities, ally },
      turn_order: [...combatFixture.turn_order, { character_id: 'ally', name: ally.name, is_player: true }],
      entity_positions: { ...combatFixture.entity_positions, ally: { x: 6, y: 5 } },
    })
    maneuverMock.mockResolvedValue({ action: 'maneuver', narration: '等待同伴选择反应攻击' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)

    const controls = await screen.findByRole('group', { name: '战斗行动命令' })
    fireEvent.click(within(controls).getByRole('button', { name: '战技', exact: true }))
    const dialog = screen.getByRole('dialog', { name: '战技选择' })
    const command = within(dialog).getByRole('button', { name: /^发动战技 指挥官突击/ })
    expect(command).toBeDisabled()
    fireEvent.change(within(dialog).getByLabelText('指挥官突击的同伴'), { target: { value: 'ally' } })
    expect(command).toBeEnabled()
    expect(maneuverMock).not.toHaveBeenCalled()
    fireEvent.click(command)

    await waitFor(() => expect(maneuverMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'commanders', 'ally', {
      combat_id: 'battle-1', character_id: 'char-1', expected_turn_token: '2:0:char-1',
      maneuver_name: 'commanders', target_id: 'ally', request_id: expect.any(String),
    }))
    expect(attackRollMock).not.toHaveBeenCalled()
  })

  it('restores and reconfirms the original maneuver through its visible recovery button', async () => {
    const intent = { request_id: 'saved-rally', combat_id: 'battle-1', character_id: 'char-1',
      expected_turn_token: '1:0:char-1', maneuver_name: 'rally', target_id: 'ally' }
    sessionStorage.setItem('combat-maneuver:sess-1', JSON.stringify(intent))
    maneuverMock.mockResolvedValue({ action: 'maneuver', narration: '振奋已结算' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByRole('button', { name: '确认战技结果' })
    await screen.findByRole('button', { name: /结束回合/ })
    expect(screen.getByRole('button', { name: /结束回合/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '确认战技结果' }))
    await waitFor(() => expect(maneuverMock).toHaveBeenCalledWith('sess-1', 'rally', 'ally', intent))
    await waitFor(() => expect(screen.queryByRole('button', { name: '确认战技结果' })).not.toBeInTheDocument())
  })

  it('restores an unfinished hit and settles damage without another attack', async () => {
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], action_used: true,
        pending_attack: { hit: true, pending_attack_id: 'saved-hit', damage_dice: '1d8', target_name: '训练假人' },
      } },
    })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const resume = await screen.findByRole('button', { name: '继续结算攻击' })
    expect(screen.getByRole('button', { name: /结束回合/ })).toBeDisabled()
    fireEvent.click(resume)
    await waitFor(() => expect(damageRollMock).toHaveBeenCalledWith('sess-1', 'saved-hit'))
    expect(attackRollMock).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByRole('button', { name: '继续结算攻击' })).not.toBeInTheDocument())
  })

  it('shows a saved end intent, retries it exactly, and stays on the returned battle', async () => {
    const body = { combat_id: 'battle-1', request_id: 'lost-end' }
    sessionStorage.setItem('combat-return-command:end:sess-1:party', JSON.stringify({ body }))
    endCombatMock.mockResolvedValue({ combat_over: false, reaction_prompt: { id: 'return-choice' } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
      <Route path="/adventure/:sessionId" element={<div>adventure destination</div>} />
    </Routes></MemoryRouter>)
    await screen.findByRole('button', { name: /结束回合/ })
    fireEvent.click(screen.getByRole('button', { name: '确认结束战斗结果' }))
    await waitFor(() => expect(endCombatMock).toHaveBeenCalledWith('sess-1', body))
    await waitFor(() => expect(screen.queryByRole('button', { name: '确认结束战斗结果' })).not.toBeInTheDocument())
    expect(screen.queryByText('adventure destination')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /结束回合/ })).toBeInTheDocument()
    expect(endTurnMock).not.toHaveBeenCalled()
  })

  it.each(['concentration', 'turn'])('recovers a pending %s command before showing enemy Feather Fall', async kind => {
    const body = { combat_id: 'battle-1', character_id: 'char-1', request_id: 'lost-return-command' }
    const turn = { delay: false, turnToken: '1:0:char-1',
      context: { combatId: 'battle-1', requestId: body.request_id } }
    const concentration = kind === 'concentration'
    const key = concentration ? 'combat-return-command:concentration:sess-1:party' : 'combat-turn-command:sess-1'
    sessionStorage.setItem(key, JSON.stringify(concentration ? { body } : turn))
    const prompt = { pending_reaction_id: 'saved-return-counter', instant_spell_id: 'return-cast',
      trigger: 'spell_cast', reactor_character_id: 'char-1', caster_id: 'enemy-1', hazard_target_id: 'enemy-1',
      spell_name: '羽落术', options: [{ type: 'counterspell', label: '反制法术（3环）', spell_slot_level: 3 }] }
    getCombatMock.mockResolvedValue({ ...combatFixture, reaction_pending: true,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], pending_spell_reaction: prompt } } })
    const recover = concentration ? endConcentrationMock : endTurnMock
    recover.mockResolvedValue({ pending_counterspell: true, reaction_prompt: prompt })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByRole('region', { name: '当前回合状态' })
    const button = screen.getByRole('button', { name: concentration ? '确认结束专注结果' : '确认回合结果' })
    expect(screen.queryByRole('dialog', { name: '反应触发' })).not.toBeInTheDocument()
    await waitFor(() => expect(button).toBeEnabled())
    fireEvent.click(button)
    await waitFor(() => expect(recover).toHaveBeenCalledExactlyOnceWith('sess-1', ...(concentration
      ? [body.character_id, body] : [turn.turnToken, turn.context])))
    await screen.findByRole('button', { name: /反制法术（3环）/ })
    expect(sessionStorage.getItem(key)).toBeNull()
    expect(useReactionMock).not.toHaveBeenCalled()
  })

  it('reconfirms a saved turn before resolving the new turn pending hit', async () => {
    sessionStorage.setItem('combat-turn-command:sess-1', JSON.stringify({ delay: false,
      turnToken: '1:0:char-1', context: { combatId: 'battle-1', requestId: 'lost-turn' } }))
    getCombatMock.mockResolvedValue({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], action_used: true,
        pending_attack: { hit: true, pending_attack_id: 'new-hit', damage_dice: '1d8', target_name: '训练假人' },
      } },
    })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '继续结算攻击' }))
    expect(damageRollMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认回合结果' }))
    await waitFor(() => expect(endTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1',
      { combatId: 'battle-1', requestId: 'lost-turn' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: '确认回合结果' })).not.toBeInTheDocument())
    expect(sessionStorage.getItem('combat-turn-command:sess-1')).toBeNull()
    expect(screen.getByRole('button', { name: '继续结算攻击' })).toBeInTheDocument()
    expect(damageRollMock).not.toHaveBeenCalled()
  })

  it.each([
    ['legendary', '传奇动作'],
    ['lair', '巢穴动作'],
  ])('waits for end-turn confirmation before showing the %s action received over WS', async (kind, title) => {
    getCombatMock.mockResolvedValue({ ...combatFixture, combat_revision: 1 })
    getSessionMock.mockResolvedValue({ ...sessionFixture, session_revision: 1, combat_revision: 2 })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)

    const end = await screen.findByRole('button', { name: /结束回合/ })
    const promptKey = kind + '_action_prompt'
    const prompt = {
      actor_id: 'enemy-1', window_id: 'boss-window', actor_name: '训练假人',
      actions: [{ id: 'boss-action', name: '峭壁震退', target_id: 'char-1' }],
    }
    const snapshot = { ...combatFixture, combat_revision: 2, [promptKey]: prompt }
    let confirmSnapshot
    getCombatMock.mockImplementationOnce(() => new Promise(resolve => { confirmSnapshot = resolve }))
    endTurnMock.mockResolvedValue({ [promptKey]: prompt, combat_revision: 2 })
    fireEvent.click(end)
    if (screen.queryByRole('button', { name: '确认结束回合' })) fireEvent.click(screen.getByRole('button', { name: '确认结束回合' }))
    await waitFor(() => expect(confirmSnapshot).toBeTypeOf('function'))

    await act(async () => {
      wsEvents.current({
        type: 'turn_changed', combat_revision: 2, event_id: 'turn-with-boss-window',
        combat: snapshot, [promptKey]: prompt,
      })
    })
    expect(screen.getByRole('button', { name: '确认回合结果' })).toBeDisabled()
    expect(screen.queryByRole('dialog', { name: title, exact: true })).not.toBeInTheDocument()

    getCombatMock.mockResolvedValue(snapshot)
    await act(async () => { confirmSnapshot(snapshot) })
    const dialog = await screen.findByRole('dialog', { name: title, exact: true })
    expect(within(dialog).getByRole('button', { name: '峭壁震退' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '确认回合结果' })).not.toBeInTheDocument()
    expect(endTurnMock).toHaveBeenCalledTimes(1)
  })

  it('clears turn recovery when the server confirms combat has ended', async () => {
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
      <Route path="/adventure/:sessionId" element={<div>Returned to adventure</div>} />
    </Routes></MemoryRouter>)
    const end = await screen.findByRole('button', { name: /结束回合/ })
    getCombatMock.mockRejectedValue(new Error('当前没有进行中的战斗'))
    endTurnMock.mockResolvedValue({ combat_over: true, outcome: 'victory' })
    fireEvent.click(end)
    if (screen.queryByRole('button', { name: '确认结束回合' })) fireEvent.click(screen.getByRole('button', { name: '确认结束回合' }))
    await waitFor(() => expect(endTurnMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(sessionStorage.getItem('combat-turn-command:sess-1')).toBeNull())
    expect(screen.queryByRole('button', { name: '确认回合结果' })).not.toBeInTheDocument()
  })

  it('recovers an old inspection before new actions without settling a later pending hit', async () => {
    const body = { character_id: 'char-1', target_id: 'enemy-1', skill: 'investigation',
      combat_id: 'battle-1', request_id: 'lost-inspection', expected_turn_token: '1:0:char-1' }
    sessionStorage.setItem('combat-check-command:sess-1', JSON.stringify({ kind: 'inspect', body }))
    getCombatMock.mockResolvedValue({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], action_used: true,
        pending_attack: { hit: true, pending_attack_id: 'new-hit', damage_dice: '1d8', target_name: '训练假人' },
      } },
    })
    inspectEnemyMock.mockResolvedValue({ check: { total: 20 }, dc: 10, success: true,
      turn_state: { action_used: true }, combat: { current_turn_index: 0, round_number: 1 } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '继续结算攻击' }))
    expect(damageRollMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '取回行动结果' }))
    await waitFor(() => expect(inspectEnemyMock).toHaveBeenCalledWith('sess-1', body))
    await waitFor(() => expect(screen.queryByRole('button', { name: '取回行动结果' })).not.toBeInTheDocument())
    expect(sessionStorage.getItem('combat-check-command:sess-1')).toBeNull()
    expect(screen.getByRole('button', { name: '继续结算攻击' })).toBeInTheDocument()
    expect(damageRollMock).not.toHaveBeenCalled()
  })

  it('recovers an interrupted move before offering the resulting Feather Fall choice', async () => {
    const body = { entity_id: 'char-1', to_x: 6, to_y: 5, combat_id: 'battle-1',
      request_id: 'lost-fall-move', expected_turn_token: '2:0:char-1' }
    sessionStorage.setItem('combat-check-command:sess-1', JSON.stringify({ kind: 'move', body }))
    const falling = { pending_reaction_id: 'saved-fall', trigger: 'fall_damage',
      reactor_character_id: 'char-1', target_id: 'char-1', target_name: 'Tester',
      options: [{ type: 'feather_fall', label: '施放羽落术', cost: '反应 + 1 环法术位' }] }
    getCombatMock.mockResolvedValue({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], movement_used: 1,
        pending_attack_reaction: falling } },
    })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByRole('region', { name: '当前回合状态' })
    const recovery = screen.getByRole('button', { name: '取回行动结果' })
    expect(screen.queryByRole('dialog', { name: '坠落时的羽落术' })).not.toBeInTheDocument()
    fireEvent.click(recovery)
    await screen.findByRole('dialog', { name: '坠落时的羽落术' })
    expect(sessionStorage.getItem('combat-check-command:sess-1')).toBeNull()
    expect(moveMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'char-1', 6, 5, '2:0:char-1',
      { request_id: 'lost-fall-move', combat_id: 'battle-1' })
    expect(useReactionMock).not.toHaveBeenCalled()
  })


  it('does not disclose the prior account’s reaction retry after logging into the same combat', async () => {
    const fall = { pending_reaction_id: 'host-private-fall', combat_id: 'battle-1', trigger: 'fall_damage',
      reactor_character_id: 'char-1', target_id: 'char-1',
      falling_targets: [{ id: 'host-passenger', name: '仅主持可见的乘客' }],
      options: [{ type: 'feather_fall', target_id: 'char-1', spell_slot_level: 1 }] }
    setUser({ user_id: 'host-user' })
    getCombatMock.mockResolvedValueOnce({ ...combatFixture, reaction_pending: true,
      turn_states: { ...combatFixture.turn_states, 'char-1': { pending_attack_reaction: fall } } })
    useReactionMock.mockRejectedValueOnce(Object.assign(new Error('response lost'), { status: 503 }))
    const combatRoute = () => render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const host = combatRoute()
    const original = await screen.findByRole('dialog', { name: '坠落时的羽落术' })
    fireEvent.click(within(original).getByRole('checkbox', { name: '仅主持可见的乘客' }))
    fireEvent.click(within(original).getByRole('button', { name: '施放羽落术 · 1环（1 名）' }))
    await screen.findByRole('button', { name: '重试上次反应' })
    expect(useReactionMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'feather_fall', 'char-1', 'char-1',
      { pendingReactionId: 'host-private-fall', combatId: 'battle-1', spellSlotLevel: 1,
        featherFallTargetIds: ['host-passenger'] })

    sessionStorage.setItem('unrelated', 'retained')
    host.unmount()
    setUser(null)
    setUser({ user_id: 'guest-user' })
    combatRoute()
    await screen.findByRole('region', { name: '当前回合状态' })
    expect(screen.queryByRole('dialog', { name: '坠落时的羽落术' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重试上次反应' })).not.toBeInTheDocument()
    expect(Object.keys(sessionStorage).filter(key => key.startsWith('combat-reaction:'))).toEqual([])
    expect(sessionStorage.getItem('unrelated')).toBe('retained')
    expect(useReactionMock).toHaveBeenCalledTimes(1)
  })

  it('confirms the original Feather Fall after refresh before offering the next owned Counterspell', async () => {
    setUser({ user_id: 'host-user' })
    const fall = { pending_reaction_id: 'fall-choice', combat_id: 'battle-1', trigger: 'fall_damage',
      reactor_character_id: 'char-1', target_id: 'char-1',
      falling_targets: [{ id: 'char-1', name: 'Tester' }, { id: 'passenger', name: '同坠乘客' }],
      options: [{ type: 'feather_fall', target_id: 'char-1', spell_slot_level: 1 }] }
    const counter = { pending_reaction_id: 'counter-choice', combat_id: 'battle-1', trigger: 'spell_cast',
      reactor_character_id: 'helper', caster_id: 'enemy-1', spell_name: '反制法术', spell_level: 3,
      options: [{ type: 'counterspell', label: '反制法术（3环）', target_id: 'enemy-1', spell_slot_level: 3 }] }
    const helper = { ...sessionFixture.player, id: 'helper', name: '反制法师', spell_slots: { '3rd': 1 } }
    const baseline = {
      ...combatFixture,
      reaction_pending: true,
      entities: { ...combatFixture.entities, helper },
      entity_positions: { ...combatFixture.entity_positions, helper: { x: 5, y: 6 } },
      turn_states: { ...combatFixture.turn_states, helper: { reaction_used: false } },
    }
    getSessionMock.mockResolvedValue({ ...sessionFixture, companions: [helper],
      controlled_character_ids: ['char-1', 'helper'] })
    getCombatMock.mockResolvedValue({ ...baseline, turn_states: { ...baseline.turn_states,
      'char-1': { ...baseline.turn_states['char-1'], pending_attack_reaction: fall } } })
    useReactionMock.mockImplementationOnce(async () => {
      getCombatMock.mockResolvedValue({ ...baseline, turn_states: { ...baseline.turn_states,
        'char-1': { ...baseline.turn_states['char-1'], reaction_used: true },
        helper: { ...baseline.turn_states.helper, pending_spell_reaction: counter } } })
      throw Object.assign(new Error('response lost after commit'), { status: 503 })
    }).mockResolvedValueOnce({ reaction_prompt: counter, pending_counterspell: true })
      .mockImplementationOnce(async () => {
        getCombatMock.mockResolvedValue({ ...baseline, reaction_pending: false })
        return { reaction_resolved: true, reaction_prompt: null }
      })

    const combatRoute = () => render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const originalView = combatRoute()

    const first = await screen.findByRole('dialog', { name: '坠落时的羽落术' })
    fireEvent.click(within(first).getByRole('checkbox', { name: '同坠乘客' }))
    fireEvent.click(within(first).getByRole('button', { name: '施放羽落术 · 1环（1 名）' }))
    await waitFor(() => expect(originalView.container.querySelector('.hud-portrait')).toHaveTextContent('反制法师'))
    originalView.unmount()
    const refreshedView = combatRoute()
    await waitFor(() => expect(refreshedView.container.querySelector('.hud-portrait')).toHaveTextContent('反制法师'))

    const retry = await screen.findByRole('button', { name: '重试上次反应' })
    expect(retry.closest('[role="dialog"]')).toHaveAccessibleName('坠落时的羽落术')
    expect(screen.queryByRole('dialog', { name: '反应触发' })).not.toBeInTheDocument()
    fireEvent.click(retry)

    const second = await screen.findByRole('dialog', { name: '反应触发' })
    const originalArgs = ['sess-1', 'feather_fall', 'char-1', 'char-1', {
      pendingReactionId: 'fall-choice', combatId: 'battle-1', spellSlotLevel: 1,
      featherFallTargetIds: ['passenger'],
    }]
    expect(useReactionMock.mock.calls).toEqual([originalArgs, originalArgs])
    fireEvent.click(within(second).getByRole('button', { name: '反制法术（3环）' }))
    await waitFor(() => expect(useReactionMock).toHaveBeenNthCalledWith(3, 'sess-1', 'counterspell', 'enemy-1',
      'helper', { pendingReactionId: 'counter-choice', combatId: 'battle-1', spellSlotLevel: 3 }))
    await waitFor(() => expect(second).not.toBeInTheDocument())
  })

  it('recovers the original shove before showing Counterspell against the target’s Feather Fall', async () => {
    const body = { action_type: 'shove', shove_type: 'push', target_id: 'enemy-1', combat_id: 'battle-1',
      request_id: 'lost-shove', expected_turn_token: '2:0:char-1' }
    sessionStorage.setItem('combat-check-command:sess-1', JSON.stringify({ kind: 'shove', body }))
    const prompt = { pending_reaction_id: 'saved-shove-counter', trigger: 'spell_cast',
      shove_feather_fall_counterspell: true, reactor_character_id: 'char-1', target_id: 'enemy-1',
      spell_name: '羽落术', options: [{ type: 'counterspell', label: '反制法术（3环）', spell_slot_level: 3 }] }
    getCombatMock.mockResolvedValue({ ...combatFixture, reaction_pending: true,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], pending_spell_reaction: prompt } },
    })
    grappleShoveMock.mockResolvedValue({ success: true, pending_movement: true, reaction_prompt: prompt })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByRole('region', { name: '当前回合状态' })
    expect(screen.queryByRole('dialog', { name: '反应触发' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '取回行动结果' }))
    await screen.findByRole('button', { name: /反制法术（3环）/ })
    expect(sessionStorage.getItem('combat-check-command:sess-1')).toBeNull()
    expect(grappleShoveMock).toHaveBeenCalledExactlyOnceWith('sess-1', body)
    expect(useReactionMock).not.toHaveBeenCalled()
  })

  it('recovers the original move before opening the saved Feather Fall counter window', async () => {
    const body = { entity_id: 'char-1', to_x: 6, to_y: 5, combat_id: 'battle-1',
      request_id: 'lost-npc-ready-move', expected_turn_token: '2:0:char-1' }
    sessionStorage.setItem('combat-check-command:sess-1', JSON.stringify({ kind: 'move', body }))
    const prompt = { pending_reaction_id: 'saved-npc-fall', instant_spell_id: 'npc-fall-cast',
      trigger: 'spell_cast', reactor_character_id: 'char-1', caster_id: 'enemy-1',
      spell_name: '羽落术', options: [{ type: 'counterspell', label: '反制法术（3环）', spell_slot_level: 3 }] }
    getCombatMock.mockResolvedValue({ ...combatFixture, reaction_pending: true,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], pending_spell_reaction: prompt } },
    })
    moveMock.mockResolvedValue({ pending_movement: true, pending_counterspell: true, reaction_prompt: prompt })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByRole('region', { name: '当前回合状态' })
    expect(screen.queryByRole('dialog', { name: '反应触发' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '取回行动结果' }))
    await screen.findByRole('button', { name: '反制法术（3环）' })
    expect(sessionStorage.getItem('combat-check-command:sess-1')).toBeNull()
    expect(moveMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'char-1', 6, 5, '2:0:char-1',
      { request_id: 'lost-npc-ready-move', combat_id: 'battle-1' })
    expect(useReactionMock).not.toHaveBeenCalled()
  })

  it('offers control handoff during combat and refreshes the current controller', async () => {
    getSessionMock.mockResolvedValue({ ...sessionFixture,
      controlled_character_ids: ['char-1'],
      game_state: { gameplay: { controllers: { 'char-1': { kind: 'human' } } } },
    })
    setControllerMock.mockResolvedValue({})
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('角色托管设置'))
    const button = await screen.findByRole('button', { name: 'Tester：交给 AI' })
    fireEvent.click(button)
    await waitFor(() => expect(setControllerMock).toHaveBeenCalledWith('sess-1', 'char-1', 'ai'))
    await waitFor(() => expect(getSessionMock.mock.calls.length).toBeGreaterThan(1))
    expect(screen.queryByLabelText('行动角色')).not.toBeInTheDocument()
  })

  it('wires the character maneuver selection into the actual movement stage', async () => {
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: { ...sessionFixture.player,
      class_resources: { superiority_dice_remaining: 3, maneuvers_known: ['evasive'] } } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByText(/结束回合/)
    fireEvent.click(screen.getByRole('button', { name: '移动', exact: true }))
    const option = await screen.findByRole('checkbox', { name: /下次移动使用闪避步法/ })
    fireEvent.click(option)
    expect(option).toBeChecked()
  })

  it('prepares an evasive move from the real page even after ordinary movement is spent', async () => {
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: { ...sessionFixture.player,
      class_resources: { superiority_dice_remaining: 3, maneuvers_known: ['evasive'] } } })
    getCombatMock.mockResolvedValue({ ...combatFixture, turn_states: { 'char-1': {
      ...combatFixture.turn_states['char-1'], movement_used: 12, movement_max: 12, base_movement_max: 6,
    } } })
    const { container } = render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByText(/结束回合/)
    fireEvent.click(container.querySelector('.unit-chip.enemy'))
    fireEvent.click(within(screen.getByRole('navigation', { name: '战斗快捷操作' }))
      .getByRole('button', { name: '准备移动', exact: true }))
    fireEvent.click(await screen.findByRole('checkbox', { name: /准备移动触发时使用闪避步法/ }))
    fireEvent.click(container.querySelector('[data-grid-key="4_5"]'))
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    await waitFor(() => expect(readyActionMock).toHaveBeenCalledWith('sess-1', 'char-1', 'enemy-1', {
      actionType: 'move', trigger: 'target_moves', moveToX: 4, moveToY: 5,
      combatId: 'battle-1', expectedTurnToken: '2:0:char-1', evasiveFootwork: true,
      requestId: expect.any(String),
    }))
    expect(moveMock).not.toHaveBeenCalled()
  })

  it.each([false, true])('declares a Ready spell through the page runtime and preserves ray targeting (%s)', async rays => {
    const spell = { name: rays ? '灼热射线' : '魔法飞弹', name_en: rays ? 'Scorching Ray' : 'Magic Missile',
      level: rays ? 2 : 1, type: 'damage', damage_dice: rays ? '2d6' : '3d4+3', casting_time: 'action', range: 24 }
    const slot = rays ? '2nd' : '1st'
    getSpellsMock.mockResolvedValue([spell])
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: { ...sessionFixture.player,
      known_spells: [spell.name_en], prepared_spells: [spell.name_en], spell_slots: { [slot]: 2 } } })
    getSkillBarMock.mockResolvedValue({ bar: [{ k: 'spell', label: '法术书', kind: 'spell',
      cost: '选择法术', available: true, requires_target: false }] })
    const { container } = render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByText(/结束回合/)
    fireEvent.click(container.querySelector('.unit-chip.enemy'))
    fireEvent.click(await screen.findByRole('button', { name: /^法术书：/ }))
    fireEvent.click(screen.getByRole('button', { name: '继续：法术书' }))
    fireEvent.click(await screen.findByRole('tab', { name: `${spell.level} 环法术，可用 2` }))
    fireEvent.click(screen.getByRole('option', { name: `选择 ${spell.name}` }))
    fireEvent.click(screen.getByRole('button', { name: `准备【${spell.name}】` }))
    await waitFor(() => expect(readyActionMock).toHaveBeenCalledWith('sess-1', 'char-1', 'enemy-1', expect.objectContaining({
      actionType: 'spell', spellName: spell.name, spellLevel: spell.level,
      combatId: 'battle-1', expectedTurnToken: '2:0:char-1', requestId: expect.any(String),
      ...(rays ? { rayTargeting: 'sequential' } : {}),
    })))
    expect(readyActionMock).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog', { name: '选择法术' })).not.toBeInTheDocument()
  })

  it.each([false, true])('uses the server Subtle preview through the spellbook with a material requirement (%s)', async material => {
    const id = `5e_2014:spell:${material ? 'chromatic-orb' : 'magic-missile'}`
    const spell = { name: material ? '繁彩球' : '魔法飞弹', name_en: material ? 'Chromatic Orb' : 'Magic Missile',
      level: 1, type: 'damage', casting_time: 'action', range: 18,
      component_definition: { spell_id: id, components: material ? ['V', 'S', 'M'] : ['V', 'S'] },
      ...(material ? { material_component: { spell_id: id, label: '单颗价值至少50金币的钻石', cost_gp: 50, consumed: false } } : {}) }
    const caster = { char_class: 'Sorcerer', level: 3, class_resources: { sorcery_points: 2, metamagic_known: ['subtle', 'extended'] },
      conditions: ['silenced'], spell_material_status: { [id]: '此法术需要言语成分，沉默时无法施放。' },
      spell_subtle_material_status: { [id]: material ? '缺少施法材料：单颗价值至少50金币的钻石' : null } }
    getSpellsMock.mockResolvedValue([spell])
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: { ...sessionFixture.player, ...caster,
      known_spells: [spell.name_en], prepared_spells: [spell.name_en] } })
    getCombatMock.mockResolvedValue({ ...combatFixture, entities: { ...combatFixture.entities,
      'char-1': { ...combatFixture.entities['char-1'], ...caster } } })
    getSkillBarMock.mockResolvedValue({ bar: [{ k: 'spell', label: '法术书', kind: 'spell',
      cost: '选择法术', available: true, requires_target: false }] })
    spellRollMock.mockResolvedValue({ pending_spell_id: 'subtle-action' })
    spellConfirmMock.mockResolvedValue({ combat_revision: 1, narration: '魔法飞弹已结算',
      target_id: 'enemy-1', target_new_hp: 1, remaining_slots: { '1st': 1 },
      class_resources: { ...caster.class_resources, sorcery_points: 1 }, turn_state: { action_used: true } })
    const { container } = render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByText(/结束回合/)
    fireEvent.click(container.querySelector('.unit-chip.enemy'))
    fireEvent.click(await screen.findByRole('button', { name: /^法术书：/ }))
    fireEvent.click(screen.getByRole('button', { name: '继续：法术书' }))
    const picker = await screen.findByRole('dialog', { name: '选择法术' })
    fireEvent.click(within(picker).getByRole('tab', { name: '1 环法术，可用 2' }))
    fireEvent.click(within(picker).getByRole('option', { name: `选择 ${spell.name}` }))
    if (material) fireEvent.change(within(picker).getByLabelText('繁彩球伤害类型'), { target: { value: 'fire' } })
    const castButton = within(picker).getByRole('button', { name: `施放【${spell.name}】` })
    expect(castButton).toBeDisabled()
    expect(castButton).toHaveAttribute('title', expect.stringContaining('言语成分'))
    fireEvent.change(within(picker).getByRole('combobox', { name: '超魔选择' }), { target: { value: 'subtle' } })
    const readyButton = within(picker).getByRole('button', { name: `准备【${spell.name}】` })
    if (material) {
      expect(readyButton).toBeDisabled()
      expect(castButton).toBeDisabled()
      expect(castButton).toHaveAttribute('title', expect.stringContaining('单颗价值至少50金币的钻石'))
      expect(spellRollMock).not.toHaveBeenCalled()
      expect(spellConfirmMock).not.toHaveBeenCalled()
      return
    }
    expect(readyButton).toBeEnabled()
    expect(castButton).toBeEnabled()
    fireEvent.click(castButton)
    await waitFor(() => expect(spellRollMock).toHaveBeenCalledExactlyOnceWith('sess-1', expect.objectContaining({
      spell_name: spell.name, spell_level: 1, metamagic: 'subtle', target_ids: ['enemy-1', 'enemy-1', 'enemy-1'],
    })))
    expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'subtle-action', {})
    expect(readyActionMock).not.toHaveBeenCalled()
  })

  it('recovers the exact Subtle Ready spell from the page before offering its saved release choice', async () => {
    const id = '5e_2014:spell:magic-missile'
    const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', casting_time: 'action',
      component_definition: { spell_id: id, components: ['V', 'S'] } }
    const caster = { char_class: 'Sorcerer', level: 3, conditions: ['silenced'],
      class_resources: { sorcery_points: 1, metamagic_known: ['subtle', 'extended'] },
      spell_material_status: { [id]: '此法术需要言语成分' }, spell_subtle_material_status: { [id]: null } }
    const battle = { ...combatFixture, entities: { ...combatFixture.entities,
      'char-1': { ...combatFixture.entities['char-1'], ...caster } } }
    getSpellsMock.mockResolvedValue([spell])
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: { ...sessionFixture.player, ...caster } })
    getCombatMock.mockResolvedValue(battle)
    getSkillBarMock.mockResolvedValue({ bar: [{ k: 'spell', label: '法术书', kind: 'spell',
      cost: '选择法术', available: true, requires_target: false }] })
    const readyAction = { action_type: 'spell', spell_name: spell.name, spell_level: 1,
      target_id: 'enemy-1', trigger: 'target_moves', metamagic: 'subtle' }
    readyActionMock.mockRejectedValueOnce(new Error('网络连接已断开')).mockResolvedValueOnce({ ready_action: readyAction })
    const page = <MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>
    const first = render(page)
    await screen.findByText(/结束回合/)
    fireEvent.click(first.container.querySelector('.unit-chip.enemy'))
    fireEvent.click(await screen.findByRole('button', { name: /^法术书：/ }))
    fireEvent.click(screen.getByRole('button', { name: '继续：法术书' }))
    const picker = await screen.findByRole('dialog', { name: '选择法术' })
    fireEvent.click(within(picker).getByRole('tab', { name: '1 环法术，可用 2' }))
    fireEvent.click(within(picker).getByRole('option', { name: '选择 魔法飞弹' }))
    const readyButton = within(picker).getByRole('button', { name: '准备【魔法飞弹】' })
    expect(readyButton).toBeDisabled()
    fireEvent.change(within(picker).getByRole('combobox', { name: '超魔选择' }), { target: { value: 'subtle' } })
    fireEvent.click(readyButton)
    await screen.findByRole('button', { name: '取回行动结果' })
    const original = readyActionMock.mock.calls[0]
    expect(original).toEqual(['sess-1', 'char-1', 'enemy-1', expect.objectContaining({ actionType: 'spell',
      spellName: spell.name, spellLevel: 1, metamagic: 'subtle', requestId: expect.any(String),
      combatId: 'battle-1', expectedTurnToken: '2:0:char-1' })])
    first.unmount()

    const trigger = { pending_reaction_id: 'ready-missiles', combat_id: 'battle-1', trigger: 'readied_spell',
      context: '训练假人的移动满足准备条件。', reactor_character_id: 'char-1', target_id: 'enemy-1',
      options: [{ type: 'ready_spell', label: '发动准备法术', character_id: 'char-1', target_id: 'enemy-1' }],
      release_targets: { required_target_id: 'enemy-1', max_targets: 3, dart_count: 3,
        candidates: [{ id: 'enemy-1', name: '训练假人' }] } }
    getCombatMock.mockResolvedValue({ ...battle, reaction_pending: true,
      entities: { ...battle.entities, 'char-1': { ...battle.entities['char-1'],
        spell_slots: { '1st': 1 }, class_resources: { ...caster.class_resources, sorcery_points: 0 } } },
      turn_states: { 'char-1': { ...battle.turn_states['char-1'], action_used: true,
        ready_action: readyAction, pending_ready_trigger: trigger } } })
    render(page)
    await screen.findByRole('region', { name: '当前回合状态' })
    const recovery = screen.getByRole('button', { name: '取回行动结果' })
    expect(screen.queryByRole('button', { name: '发动准备法术（3 枚飞弹）' })).not.toBeInTheDocument()
    expect(recovery).toBeEnabled()
    fireEvent.click(recovery)
    expect(readyActionMock.mock.calls).toEqual([original, original])
    await waitFor(() => expect(sessionStorage.getItem('combat-check-command:sess-1')).toBeNull())
    const release = await screen.findByRole('button', { name: '发动准备法术（3 枚飞弹）' })
    expect(screen.getByLabelText('释放第 1 枚飞弹目标')).toBeDisabled()
    fireEvent.click(release)
    await waitFor(() => expect(useReactionMock).toHaveBeenCalledExactlyOnceWith('sess-1', 'ready_spell', 'enemy-1', 'char-1',
      expect.objectContaining({ pendingReactionId: 'ready-missiles', readySpellTargetIds: ['enemy-1', 'enemy-1', 'enemy-1'] })))
    expect(useReactionMock.mock.calls[0][4]).not.toHaveProperty('metamagic')
    expect(spellRollMock).not.toHaveBeenCalled()
    expect(spellConfirmMock).not.toHaveBeenCalled()
  })

  it('can prepare for a banished target to return without selecting it for an immediate attack', async () => {
    getCombatMock.mockResolvedValue({ ...combatFixture,
      entities: { ...combatFixture.entities, 'enemy-1': { ...combatFixture.entities['enemy-1'],
        banishment: { status: 'active', rounds_remaining: 7 } } },
      entity_positions: { 'char-1': combatFixture.entity_positions['char-1'] } })
    const { container } = render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByText(/结束回合/)
    expect(container.querySelector('.unit-chip.enemy')).toBeDisabled()
    const target = await screen.findByRole('combobox', { name: '准备攻击目标' })
    fireEvent.change(target, { target: { value: 'enemy-1' } })
    fireEvent.click(screen.getByRole('button', { name: '准备攻击', exact: true }))
    await waitFor(() => expect(readyActionMock).toHaveBeenCalledWith('sess-1', 'char-1', 'enemy-1', {
      combatId: 'battle-1', expectedTurnToken: '2:0:char-1', requestId: expect.any(String),
      isRanged: false, attackManeuver: undefined,
    }))
    expect(attackRollMock).not.toHaveBeenCalled()
    expect(container.querySelector('.unit-chip.enemy')).toHaveAttribute('aria-pressed', 'false')
  })

  it('declares a precision Ready attack from the real page', async () => {
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: { ...sessionFixture.player,
      class_resources: { superiority_dice_remaining: 3, maneuvers_known: ['precision'] } } })
    const { container } = render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    await screen.findByText(/结束回合/)
    fireEvent.click(container.querySelector('.unit-chip.enemy'))
    fireEvent.click(screen.getByRole('checkbox', { name: '预用精准' }))
    fireEvent.click(screen.getByRole('button', { name: '准备攻击', exact: true }))
    await waitFor(() => expect(readyActionMock).toHaveBeenCalledWith('sess-1', 'char-1', 'enemy-1', {
      combatId: 'battle-1', expectedTurnToken: '2:0:char-1', requestId: expect.any(String),
      isRanged: false, attackManeuver: 'precision',
    }))
    expect(attackRollMock).not.toHaveBeenCalled()
  })

  it('能从加载态切到战斗 HUD，且不触发 hook 顺序错误', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    expect(container.querySelector('.combat-loading-shell')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveClass('combat-loading-text')

    await screen.findByText(/结束回合/)
    expect(container.querySelector('.combat-page-shell')).toBeInTheDocument()
    expect(roomsGetMock).not.toHaveBeenCalled()

    const errors = errSpy.mock.calls
      .map(c => c.join(' '))
      .filter(s => /Rendered more hooks|change in the order of Hooks|ReferenceError|Cannot access/.test(s))
    expect(errors).toEqual([])

    errSpy.mockRestore()
  })

  it('offers read-only reconnect after an outage and restores a saved hit without resending it', async () => {
    getCombatMock.mockRejectedValueOnce(Object.assign(new Error('502 Bad Gateway'), { status: 502 }))
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const reconnect = await screen.findByRole('button', { name: '重新连接' })
    expect(screen.getByText(/正在自动重试/)).toBeInTheDocument()
    expect(screen.queryByText(/502 Bad Gateway/)).not.toBeInTheDocument()
    let resolveSnapshot
    getCombatMock.mockImplementationOnce(() => new Promise(resolve => { resolveSnapshot = resolve }))
    fireEvent.click(reconnect)
    expect(screen.getByRole('button', { name: '正在连接…' })).toBeDisabled()
    await act(async () => resolveSnapshot({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], action_used: true,
        pending_attack: { hit: true, pending_attack_id: 'saved-hit', damage_dice: '1d8', target_name: '训练假人' },
      } },
    }))
    await screen.findByRole('button', { name: '继续结算攻击' })
    expect(screen.queryByText(/暂时无法同步战场/)).not.toBeInTheDocument()
    expect(attackRollMock).not.toHaveBeenCalled()
    expect(damageRollMock).not.toHaveBeenCalled()
    expect(endTurnMock).not.toHaveBeenCalled()
  })

  it('can open the player character sheet from combat', async () => {
    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
          <Route path="/character/:characterId" element={<div>角色卡页面</div>} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/结束回合/)
    fireEvent.click(screen.getByRole('button', { name: /角色卡/ }))

    await waitFor(() => {
      expect(screen.getByText('角色卡页面')).toBeInTheDocument()
    })
  })

  it('does not mount a stale initial room snapshot below the combat session revision', async () => {
    wsConnectedMock.mockReturnValue(true)
    getCombatMock.mockResolvedValue({ ...combatFixture, combat_revision: 2 })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      session_revision: 5,
      is_multiplayer: true,
    })
    roomsGetMock.mockResolvedValue({
      is_multiplayer: true,
      session_id: 'sess-1',
      session_revision: 4,
      room_code: 'stale-room',
      members: [
        { user_id: 'stale-user', display_name: 'Stale User', character_id: 'char-1', is_online: true },
      ],
    })

    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => expect(document.querySelector('.end-turn-mega')).toBeDisabled())
    await waitFor(() => expect(roomsGetMock).toHaveBeenCalledWith('sess-1'))
    expect(screen.queryByText('stale-room')).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '多人战斗回合状态' })).not.toBeInTheDocument()
  })

  it('keeps the accepted room when reconnect returns an older room revision', async () => {
    wsConnectedMock.mockReturnValue(false)
    getCombatMock.mockResolvedValue({ ...combatFixture, combat_revision: 2 })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      session_revision: 5,
      is_multiplayer: true,
    })
    roomsGetMock
      .mockResolvedValueOnce({
        is_multiplayer: true,
        session_id: 'sess-1',
        session_revision: 5,
        room_code: 'current-room',
        members: [
          { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true },
        ],
      })
      .mockResolvedValue({
        is_multiplayer: true,
        session_id: 'sess-1',
        session_revision: 4,
        room_code: 'stale-reconnect-room',
        members: [
          { user_id: 'stale-user', display_name: 'Stale User', character_id: 'char-1', is_online: true },
        ],
      })

    const view = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByText(/current-room/)).toBeInTheDocument()
    wsConnectedMock.mockReturnValue(true)
    view.rerender(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => expect(roomsGetMock).toHaveBeenCalledTimes(2))
    expect(screen.getByText(/current-room/)).toBeInTheDocument()
    expect(screen.queryByText(/stale-reconnect-room/)).not.toBeInTheDocument()
  })

  it('returns to Adventure when combat has already ended before refresh completes', async () => {
    getCombatMock.mockRejectedValue(new Error('当前没有进行中的战斗'))

    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
          <Route path="/adventure/:sessionId" element={<div>Adventure restored</div>} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText('Adventure restored')
    expect(getSessionMock).toHaveBeenCalled()
    expect(screen.queryByText(/鍔犺浇鎴樻枟/)).not.toBeInTheDocument()
  })

  it('can use a consumable directly from combat', async () => {
    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/结束回合/)
    fireEvent.click(screen.getByRole('button', { name: /使用 治疗药水/ }))

    await waitFor(() => {
      expect(useItemMock).toHaveBeenCalledWith('char-1', 'Healing Potion', {
        session_id: 'sess-1',
        use_in_combat: true,
        combat_id: combatFixture.combat_id || combatFixture.id,
        expected_turn_token: '2:0:char-1',
      })
      expect(screen.getByText(/治疗药水 恢复 5 HP/)).toBeInTheDocument()
      expect(getCombatMock.mock.calls.length).toBeGreaterThan(1)
    })
  })

  it('completes the server-saved Slow spell from the battlefield after refreshing', async () => {
    const choice = { available: true, pending_spell_id: 'delayed-missile', spell_name: '魔法飞弹' }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ narration: '完成了延后的魔法飞弹。', log_id: 'completed-delayed',
      remaining_slots: { '1st': 1 }, turn_state: { action_used: true } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const button = await screen.findByRole('button', { name: '完成施法' })
    expect(spellConfirmMock).not.toHaveBeenCalled()
    fireEvent.click(button)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledWith('sess-1', choice.pending_spell_id, {}))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('finishes a Slow-delayed spell against the newly selected battlefield target', async () => {
    const choice = { available: true, pending_spell_id: 'delayed-missile', spell_name: '魔法飞弹',
      target_ids: ['original-enemy'] }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'retargeted-delayed',
      remaining_slots: { '1st': 1 }, turn_state: { action_used: true } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const initiative = await screen.findByRole('region', { name: '先攻顺序' })
    fireEvent.click(within(initiative).getByRole('button', { name: /训练假人，先攻/ }))
    fireEvent.click(await screen.findByRole('button', { name: '改用所选目标完成' }))
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledWith('sess-1', choice.pending_spell_id,
      { completionTargetIds: ['enemy-1'] }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('completes a paid Twinned spell with its original pair even when another token is selected', async () => {
    const choice = { available: true, pending_spell_id: 'delayed-twin', spell_name: '治愈创伤',
      target_ids: ['original-ally', 'char-1'], target_selection_locked: true }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'delayed-twin-result', turn_state: { action_used: true } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    const initiative = await screen.findByRole('region', { name: '先攻顺序' })
    fireEvent.click(within(initiative).getByRole('button', { name: /训练假人，先攻/ }))
    expect(screen.queryByRole('button', { name: '改用所选目标完成' })).not.toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: '完成施法' }))
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1', choice.pending_spell_id, {}))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it.each([
    ['火焰射线', 'objects', '火焰射线攻击目标', { hp_max: 30, hp_current: 30 }],
    ['枯萎术', 'plants', '枯萎术受术目标', {}],
  ])('finishes %s against a selected scene target without proposing a new spell', async (name, group, label, health) => {
    const choice = { available: true, pending_spell_id: 'scene-delayed', spell_name: name, target_ids: ['enemy-1'] }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      [group]: [{ id: 'scene-target', name: '场景目标', position: combatFixture.entity_positions['char-1'], ...health }],
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'scene-delayed-result' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('改选场景目标'))
    const finish = screen.getByRole('button', { name: '对所选场景目标完成' })
    expect(finish).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox', { name: label }), { target: { value: 'scene-target' } })
    fireEvent.click(finish)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1', choice.pending_spell_id,
      { completionTargetIds: ['scene-target'] }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('requests the replacement Stoneskin target and enables only its accepted completion', async () => {
    const choice = { available: true, pending_spell_id: 'delayed-stone', spell_name: '石皮', target_ids: ['old-ally'] }
    const snapshot = consents => ({ ...combatFixture, spell_consents: consents,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    const grant = { id: 'consent-1', spell_id: '5e_2014:spell:stoneskin', version: 2,
      caster_id: 'char-1', target_id: 'enemy-1', caster_name: 'Tester', target_name: '训练假人',
      status: 'accepted', can_decide: false }
    getCombatMock.mockResolvedValue(snapshot([]))
    spellConsentMock.mockImplementation(async () => {
      getCombatMock.mockResolvedValue(snapshot([grant]))
      return { status: 'accepted', version: 2 }
    })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'delayed-stone-result' })
    setUser({ id: 'test-consent-user', username: 'tester' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    expect(await screen.findByRole('button', { name: '完成施法' })).toBeDisabled()
    const initiative = screen.getByRole('region', { name: '先攻顺序' })
    fireEvent.click(within(initiative).getByRole('button', { name: /训练假人，先攻/ }))
    const finish = screen.getByRole('button', { name: '改用所选目标完成' })
    expect(finish).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '请求目标同意' }))
    await waitFor(() => expect(spellConsentMock).toHaveBeenCalledExactlyOnceWith('sess-1',
      expect.objectContaining({ caster_id: 'char-1', target_id: 'enemy-1', action: 'request', expected_version: 0 })))
    await waitFor(() => expect(finish).toBeEnabled())
    expect(spellConfirmMock).not.toHaveBeenCalled()
    fireEvent.click(finish)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1',
      choice.pending_spell_id, { completionTargetIds: ['enemy-1'] }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it.each([
    ['thunderwave', '雷鸣波', '8_5', { direction: '1_0', include_origin: true, face_offset_ft: 5 },
      { completionAoeDirection: '-1_0', completionAreaIncludeOrigin: false, completionAreaFaceOffsetFt: 0 }],
    ['ice_storm', '冰风暴', '6_5_40', { origin_height: 40 }, { completionAoeCenter: '6_5' }],
  ])('finishes delayed %s with a new geometry choice', async (kind, name, center, settings, options) => {
    const choice = { available: true, pending_spell_id: 'delayed-area-geometry', spell_name: name,
      aoe_center: center, area_selection: { kind, ...settings } }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'new-delayed-geometry' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    if (kind === 'thunderwave') {
      fireEvent.click(await screen.findByText('改选范围'))
      fireEvent.change(screen.getByLabelText('法术方向'), { target: { value: '-1_0' } })
      fireEvent.change(screen.getByLabelText('范围侧向偏移（尺）'), { target: { value: '0' } })
      fireEvent.click(screen.getByLabelText('包含施法者所在格'))
    } else {
      fireEvent.click(await screen.findByText('改选落点'))
      fireEvent.change(screen.getByLabelText('冰风暴圆心高度'), { target: { value: '0' } })
    }
    fireEvent.click(screen.getByRole('button', { name: '按新范围完成' }))
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1', choice.pending_spell_id, options))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('finishes a Slow-delayed area spell at a different cell at the saved height', async () => {
    const choice = { available: true, pending_spell_id: 'delayed-area', spell_name: '冰风暴', aoe_center: '6_5_40:top' }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'moved-delayed',
      remaining_slots: { '4th': 1 }, turn_state: { action_used: true } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('改选落点'))
    const picker = screen.getByRole('region', { name: '选择法术中心' })
    fireEvent.click(within(picker).getByRole('button', { name: /空格 3,3/ }))
    fireEvent.click(screen.getByRole('button', { name: '在新落点完成' }))
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledWith('sess-1', choice.pending_spell_id,
      { completionAoeCenter: '3_3_40:top' }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it.each([['missile', '魔法飞弹', '第 2 枚飞弹目标'], ['ray', '灼热射线', '第 2 束目标']])(
    'finishes a Slow-delayed %s with a new allocation', async (kind, spellName, option) => {
      const choice = { available: true, pending_spell_id: 'allocated-delayed', spell_name: spellName,
        target_ids: ['enemy-1'], target_allocation: { kind, targets: ['enemy-1', 'enemy-1', 'enemy-1'] } }
      getCombatMock.mockResolvedValueOnce({ ...combatFixture,
        turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
      spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'allocated-delayed-result' })
      render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
        <Route path="/combat/:sessionId" element={<Combat />} />
      </Routes></MemoryRouter>)
      fireEvent.click(await screen.findByText('分配多个目标'))
      fireEvent.change(screen.getByRole('combobox', { name: option }), { target: { value: 'char-1' } })
      fireEvent.click(screen.getByRole('button', { name: '按所选分配完成' }))
      await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledWith('sess-1', choice.pending_spell_id,
        { completionTargetIds: ['enemy-1', 'char-1', 'enemy-1'] }))
      expect(spellRollMock).not.toHaveBeenCalled()
    })

  it('finishes a Slow-delayed cube with a new cell and newly selected occupants', async () => {
    const choice = { available: true, pending_spell_id: 'slow-cube-delayed', spell_name: '缓慢术', aoe_center: '9_5_0:east',
      slow_selection: { targets: ['old-enemy'], include_origin: true } }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'moved-slow-delayed' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('改选落点或受术者'))
    const picker = screen.getByRole('region', { name: '选择法术中心' })
    fireEvent.click(within(picker).getByRole('button', { name: /空格 7,6/ }))
    const finish = screen.getByRole('button', { name: '按所选落点和目标完成' })
    expect(finish).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '训练假人' }))
    fireEvent.click(finish)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledWith('sess-1', choice.pending_spell_id,
      { completionTargetIds: ['enemy-1'], completionAoeCenter: '7_6_0:east' }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('changes a delayed Slow cube face, elevation and origin selection before spending the action', async () => {
    const choice = { available: true, pending_spell_id: 'slow-cube-new-geometry', spell_name: '缓慢术',
      aoe_center: '6_5_40:west', slow_selection: { targets: ['enemy-1'], include_origin: true } }
    const combat = { ...combatFixture, entities: {
      ...combatFixture.entities, 'at-origin': { ...combatFixture.entities['enemy-1'], id: 'at-origin', name: '原点生物' },
    }, entity_positions: {
      ...combatFixture.entity_positions, 'enemy-1': { x: 7, y: 5, z: 40 }, 'at-origin': { x: 6, y: 5 },
    }, turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } }
    getCombatMock.mockResolvedValueOnce(combat)
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'moved-slow-cube' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('改选落点或受术者'))
    fireEvent.change(screen.getByLabelText('出发面'), { target: { value: 'east' } })
    const height = screen.getByRole('spinbutton', { name: '原点高度（尺）' })
    const finish = screen.getByRole('button', { name: '按所选落点和目标完成' })
    fireEvent.change(height, { target: { value: '-1' } })
    expect(finish).toBeDisabled()
    fireEvent.change(height, { target: { value: '0' } })
    fireEvent.click(screen.getByRole('checkbox', { name: '原点生物' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '可选原点处的生物' }))
    expect(screen.queryByRole('checkbox', { name: '原点生物' })).not.toBeInTheDocument()
    expect(finish).toBeDisabled()
    expect(spellConfirmMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Tester' }))
    fireEvent.click(finish)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1',
      choice.pending_spell_id, { completionAoeCenter: '6_5_0:east',
        completionAreaIncludeOrigin: false, completionTargetIds: ['char-1'] }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('resets a delayed five-slot Confusion sphere to the ground and previews its current occupants', async () => {
    const choice = { available: true, pending_spell_id: 'confusion-height', spell_name: '混乱术', aoe_center: '7_5_30',
      area_selection: { kind: 'confusion', origin_height: 30, spell_level: 5 } }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      entity_positions: { ...combatFixture.entity_positions, 'enemy-1': { x: 10, y: 5 } },
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'lowered-confusion' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('改选落点'))
    const height = screen.getByRole('spinbutton', { name: '混乱术球心高度（尺）' })
    const finish = screen.getByRole('button', { name: '按新范围完成' })
    expect(height).toHaveValue(30)
    expect(finish).toBeDisabled()
    fireEvent.change(height, { target: { value: '91' } })
    expect(finish).toBeDisabled()
    fireEvent.change(height, { target: { value: '0' } })
    expect(screen.getByText(/15 尺.*训练假人/)).toBeInTheDocument()
    expect(spellConfirmMock).not.toHaveBeenCalled()
    fireEvent.click(finish)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1',
      choice.pending_spell_id, { completionAoeCenter: '7_5' }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('previews a delayed Sleep sphere and submits its new height with the original receipt', async () => {
    const choice = { available: true, pending_spell_id: 'sleep-height', spell_name: '睡眠', aoe_center: '7_5_5',
      area_selection: { kind: 'sleep', origin_height: 5, spell_level: 4 } }
    getCombatMock.mockResolvedValueOnce({ ...combatFixture,
      entity_positions: { ...combatFixture.entity_positions, 'enemy-1': { x: 7, y: 5, z: 30 } },
      turn_states: { 'char-1': { ...combatFixture.turn_states['char-1'], slow_spell_completions: [choice] } } })
    spellConfirmMock.mockResolvedValue({ action: 'spell', log_id: 'raised-sleep' })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByText('改选落点'))
    const height = screen.getByRole('spinbutton', { name: '睡眠术球心高度（尺）' })
    const finish = screen.getByRole('button', { name: '按新范围完成' })
    expect(height).toHaveValue(5)
    expect(finish).toBeDisabled()
    expect(screen.getByText(/范围预览.*20 尺/)).not.toHaveTextContent('训练假人')
    fireEvent.change(height, { target: { value: '10' } })
    expect(screen.getByText(/范围预览.*20 尺/)).toHaveTextContent('训练假人')
    fireEvent.click(finish)
    await waitFor(() => expect(spellConfirmMock).toHaveBeenCalledExactlyOnceWith('sess-1',
      choice.pending_spell_id, { completionAoeCenter: '7_5_10' }))
    expect(spellRollMock).not.toHaveBeenCalled()
  })

  it('lets the active multiplayer owner end their combat turn', async () => {
    wsConnectedMock.mockReturnValue(true)
    const ownerCombat = {
      ...combatFixture,
      current_turn_index: 0,
      turn_order: [
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
        },
      },
      entity_positions: {
        ...combatFixture.entity_positions,
        'guest-char': { x: 5, y: 5 },
      },
      turn_states: {
        'guest-char': { action_used: false, movement_used: 0, movement_max: 6 },
      },
    }
    const ownerSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        ...sessionFixture.player,
        id: 'guest-char',
        name: 'Guest Hero',
      },
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      room_code: '234567',
      members: [
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))
    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockResolvedValue(ownerCombat)
    getSessionMock.mockResolvedValue(ownerSession)
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 1 })

    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    const endTurnButton = await screen.findByRole('button', { name: /结束回合/ })
    await waitFor(() => expect(endTurnButton).not.toBeDisabled())
    fireEvent.click(endTurnButton)
    if (screen.queryByRole('button', { name: '确认结束回合' })) fireEvent.click(screen.getByRole('button', { name: '确认结束回合' }))

    await waitFor(() => {
      expect(endTurnMock).toHaveBeenCalledWith('sess-1', '2:0:guest-char', expect.objectContaining({ combatId: expect.any(String), requestId: expect.any(String) }))
    })
  })

  it('pauses multiplayer combat controls while websocket sync is unavailable', async () => {
    wsConnectedMock.mockReturnValue(false)
    const ownerCombat = {
      ...combatFixture,
      current_turn_index: 0,
      turn_order: [
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
        },
      },
      entity_positions: {
        ...combatFixture.entity_positions,
        'guest-char': { x: 5, y: 5 },
      },
      turn_states: {
        'guest-char': { action_used: false, movement_used: 0, movement_max: 6 },
      },
    }
    const ownerSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        ...sessionFixture.player,
        id: 'guest-char',
        name: 'Guest Hero',
      },
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      room_code: '234567',
      members: [
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))
    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockResolvedValue(ownerCombat)
    getSessionMock.mockResolvedValue(ownerSession)
    getSkillBarMock.mockResolvedValue({
      bar: [
        { k: 'atk', label: '攻击', glyph: 'A', cost: '动作', key: '1', kind: 'attack', available: true },
      ],
    })

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/同步中 · 暂停战斗操作/)
    const syncButton = screen.getByRole('button', { name: /同步中/ })
    expect(syncButton).toBeDisabled()

    const enemyChip = container.querySelector('.unit-chip.enemy')
    expect(enemyChip).toBeTruthy()
    fireEvent.click(enemyChip)
    await waitFor(() => {
      expect(container.querySelector('.target-card')).toHaveTextContent(ownerCombat.entities['enemy-1'].name)
    })

    const attackSlot = container.querySelector('.slot-key.attack')
    expect(attackSlot).toBeTruthy()
    fireEvent.click(attackSlot)
    fireEvent.click(syncButton)

    expect(attackRollMock).not.toHaveBeenCalled()
    expect(endTurnMock).not.toHaveBeenCalled()
  })

  it('applies a duplicated revisioned combat_update log only once', async () => {
    getCombatMock.mockResolvedValue({ ...combatFixture, combat_revision: 7 })
    getSessionMock.mockResolvedValue({ ...sessionFixture, session_revision: 4 })

    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/结束回合/)
    await waitFor(() => expect(wsEvents.current).toEqual(expect.any(Function)))
    const event = {
      type: 'combat_update',
      event_id: 'combat-8',
      combat_revision: 8,
      action: 'attack',
      narration: 'One committed attack',
      combat: { ...combatFixture, combat_revision: 8 },
    }

    await act(async () => {
      wsEvents.current(event)
      await Promise.resolve()
    })

    expect(await screen.findAllByText('One committed attack')).toHaveLength(1)
    await waitFor(() => expect(getCombatMock.mock.calls.length).toBeGreaterThan(1))
    const callsAfterFirstDelivery = getCombatMock.mock.calls.length

    await act(async () => {
      wsEvents.current(event)
      await Promise.resolve()
    })

    expect(screen.getAllByText('One committed attack')).toHaveLength(1)
    expect(getCombatMock).toHaveBeenCalledTimes(callsAfterFirstDelivery)
  })

  it('allows read-only reconnect on a loaded battlefield while failed revision recovery blocks actions', async () => {
    wsConnectedMock.mockReturnValue(true)
    const ownerCombat = {
      ...combatFixture,
      combat_revision: 3,
      current_turn_index: 0,
      turn_order: [
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
        },
      },
      turn_states: {
        'guest-char': { action_used: false, movement_used: 0, movement_max: 6 },
      },
    }
    const ownerSession = {
      ...sessionFixture,
      session_revision: 3,
      is_multiplayer: true,
      player: { ...sessionFixture.player, id: 'guest-char', name: 'Guest Hero' },
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      session_revision: 3,
      room_code: '234567',
      members: [
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))
    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockResolvedValueOnce(ownerCombat)
    getSessionMock.mockResolvedValue(ownerSession)

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    const endTurnButton = await screen.findByRole('button', { name: /结束回合/ })
    await waitFor(() => expect(endTurnButton).not.toBeDisabled())
    getCombatMock.mockRejectedValue(new Error('combat refresh failed'))

    await act(async () => {
      wsEvents.current({
        type: 'combat_update',
        event_id: 'combat-5',
        combat_revision: 5,
        action: 'attack',
        narration: 'Missed revision four',
        combat: { ...ownerCombat, combat_revision: 5 },
      })
      await Promise.resolve()
    })

    await waitFor(() => expect(screen.getByRole('button', { name: /同步中/ })).toBeDisabled())
    expect(await screen.findByTitle('combat refresh failed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /同步中/ }))
    expect(endTurnMock).not.toHaveBeenCalled()

    fireEvent.click(container.querySelector('.combat-turn-danger-action'))
    expect(screen.queryByRole('dialog', { name: '强制结束战斗' })).not.toBeInTheDocument()
    expect(endCombatMock).not.toHaveBeenCalled()

    const reconnect = screen.getByRole('button', { name: '重新连接' })
    expect(reconnect).toBeEnabled()
    expect(screen.getByRole('button', { name: /^► 移动$/ })).toBeDisabled()
    let resolveCombat
    let resolveSession
    getCombatMock.mockResolvedValue({ ...ownerCombat, combat_revision: 5 })
    getCombatMock.mockImplementationOnce(() => new Promise(resolve => { resolveCombat = resolve }))
    getSessionMock.mockImplementationOnce(() => new Promise(resolve => { resolveSession = resolve }))
    const combatReads = getCombatMock.mock.calls.length
    const sessionReads = getSessionMock.mock.calls.length
    fireEvent.click(reconnect)
    const connecting = screen.getByRole('button', { name: '正在连接…' })
    expect(connecting).toBeDisabled()
    fireEvent.click(connecting)
    expect(getCombatMock).toHaveBeenCalledTimes(combatReads + 1)
    expect(getSessionMock).toHaveBeenCalledTimes(sessionReads)
    expect(screen.getByRole('button', { name: /同步中/ })).toBeDisabled()

    await act(async () => resolveCombat({ ...ownerCombat, combat_revision: 5 }))
    expect(getSessionMock).toHaveBeenCalledTimes(sessionReads + 1)
    // A successful combat GET alone cannot release the mutation lock.
    expect(screen.getByRole('button', { name: /同步中/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /^► 移动$/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: '正在连接…' })).toBeDisabled()
    await act(async () => resolveSession(ownerSession))

    await waitFor(() => expect(screen.getByRole('button', { name: /结束回合/ })).toBeEnabled())
    expect(screen.queryByRole('button', { name: '重新连接' })).not.toBeInTheDocument()
    expect(screen.queryByText(/暂时无法同步战场/)).not.toBeInTheDocument()
    expect(endTurnMock).not.toHaveBeenCalled()
    expect(moveMock).not.toHaveBeenCalled()
    expect(attackRollMock).not.toHaveBeenCalled()
    expect(useReactionMock).not.toHaveBeenCalled()
    expect(aiTurnMock).not.toHaveBeenCalled()
  })

  it('rejects a stale standalone session snapshot after combat ends', async () => {
    getCombatMock.mockResolvedValue({ ...combatFixture, combat_revision: 3 })
    getSessionMock.mockResolvedValueOnce({ ...sessionFixture, session_revision: 5 })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      session_revision: 4,
      game_state: {
        thrown_weapon_recovery_pool: {
          items: [{
            id: 'stale-javelin',
            character_id: 'char-1',
            status: 'available',
            weapon: 'Stale Javelin',
            quantity: 1,
          }],
        },
      },
    })

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>,
    )

    await waitFor(() => expect(container.querySelector('.combat-page-shell')).toBeTruthy())
    await act(async () => {
      wsEvents.current?.({
        type: 'combat_update',
        event_id: 'combat-4-terminal',
        combat_revision: 4,
        combat: { ...combatFixture, combat_revision: 4 },
        combat_over: true,
        outcome: 'victory',
        lair_action_prompt: { source_id: 'lair-1', options: [] },
      })
      await Promise.resolve()
    })

    await waitFor(() => expect(container.querySelector('.combat-outcome-overlay')).toBeTruthy())
    await waitFor(() => expect(getSessionMock.mock.calls.length).toBeGreaterThanOrEqual(2))
    expect(container.querySelector('.thrown-recovery-panel')).toBeNull()
  })

  it('programmatically blocks thrown-weapon recovery during failed revision synchronization', async () => {
    wsConnectedMock.mockReturnValue(true)
    const ownerCombat = { ...combatFixture, combat_revision: 3 }
    const ownerSession = {
      ...sessionFixture,
      session_revision: 5,
      is_multiplayer: true,
      game_state: {
        thrown_weapon_recovery_pool: {
          items: [{
            id: 'javelin-1',
            character_id: 'char-1',
            status: 'available',
            weapon: 'Javelin',
            quantity: 1,
          }],
        },
      },
    }
    roomsGetMock.mockResolvedValue({
      is_multiplayer: true,
      session_id: 'sess-1',
      session_revision: 5,
      room_code: '234567',
      members: [{ user_id: 'guest-user', character_id: 'char-1', is_online: true }],
    })
    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))
    getCombatMock.mockResolvedValue(ownerCombat)
    getSessionMock.mockResolvedValue(ownerSession)

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>,
    )

    await waitFor(() => expect(container.querySelector('.combat-page-shell')).toBeTruthy())
    await act(async () => {
      wsEvents.current?.({
        type: 'combat_update',
        event_id: 'combat-4-terminal',
        combat_revision: 4,
        combat: { ...ownerCombat, combat_revision: 4 },
        combat_over: true,
        outcome: 'victory',
        lair_action_prompt: { source_id: 'lair-1', options: [] },
      })
      await Promise.resolve()
    })
    let recoverButton
    await waitFor(() => {
      recoverButton = container.querySelector('.thrown-recovery-panel button')
      expect(recoverButton).toBeTruthy()
    })

    getCombatMock.mockRejectedValue(new Error('combat recovery failed'))
    await act(async () => {
      wsEvents.current?.({
        type: 'combat_update',
        event_id: 'combat-6-gap',
        combat_revision: 6,
        combat: { ...ownerCombat, combat_revision: 6 },
      })
      await Promise.resolve()
    })
    await waitFor(() => expect(screen.getByTitle('combat recovery failed')).toBeInTheDocument())
    fireEvent.click(recoverButton)

    expect(recoverThrownWeaponsMock).not.toHaveBeenCalled()
  })

  it('restores multiplayer combat turn, battlefield state, hp, and pending reaction after refresh', async () => {
    wsConnectedMock.mockReturnValue(true)
    const restoredCombat = {
      ...combatFixture,
      round_number: 4,
      current_turn_index: 1,
      feather_fall_descents: [{
        character_id: 'guest-char', name: 'Guest Hero', status: 'descending',
        remaining_feet: 10, remaining_rounds: 8,
      }],
      turn_order: [
        { character_id: 'host-char', name: 'Host Hero', is_player: true, initiative: 18 },
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'host-char': {
          id: 'host-char',
          name: 'Host Hero',
          is_enemy: false,
          hp_current: 12,
          hp_max: 12,
          ac: 16,
          char_class: 'Fighter',
        },
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
          hp_current: 5,
          hp_max: 18,
          ac: 15,
          char_class: 'Wizard',
          derived: {
            hp_max: 18,
            ac: 15,
            initiative: 3,
            spell_save_dc: 14,
          },
        },
        'enemy-1': {
          ...combatFixture.entities['enemy-1'],
          hp_current: 2,
          hp_max: 10,
        },
      },
      entity_positions: {
        'host-char': { x: 9, y: 6 },
        'guest-char': { x: 10, y: 6 },
        'enemy-1': { x: 12, y: 6 },
      },
      turn_states: {
        'host-char': { action_used: false, movement_used: 0, movement_max: 6 },
        'guest-char': {
          action_used: true,
          bonus_action_used: false,
          reaction_used: false,
          movement_used: 3,
          movement_max: 6,
          pending_attack_reaction: {
            trigger: 'incoming_attack',
            attacker_id: 'enemy-1',
            attacker_name: '训练假人',
            target_id: 'guest-char',
            reactor_character_id: 'guest-char',
            reactor_name: 'Guest Hero',
            incoming_damage: 7,
            target_hp_before_damage: 5,
            attack_roll: 17,
            player_ac: 15,
            available_reactions: [
              { type: 'shield', name: 'Shield', cost: '1环法术位', damage_prevented: 7 },
            ],
          },
        },
      },
    }
    const restoredSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        ...sessionFixture.player,
        id: 'guest-char',
        name: 'Guest Hero',
        hp_current: 5,
        hp_max: 18,
        char_class: 'Wizard',
        level: 3,
        spell_slots: { '1st': 1 },
        derived: {
          ...sessionFixture.player.derived,
          hp_max: 18,
          ac: 15,
          initiative: 3,
          spell_save_dc: 14,
        },
      },
      logs: [
        { id: 'combat-log-1', log_type: 'combat', role: 'system', content: '上一轮命中，等待反应。' },
      ],
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      room_code: '234567',
      host_user_id: 'host-user',
      members: [
        { user_id: 'host-user', display_name: 'Host', character_id: 'host-char', is_online: true },
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))
    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockResolvedValue(restoredCombat)
    getSessionMock.mockResolvedValue(restoredSession)

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/当前回合：Guest（Guest Hero）/)
    expect(screen.getAllByText('你的回合').length).toBeGreaterThan(0)
    expect(screen.getByText('R 4')).toBeInTheDocument()
    expect(screen.getByText('上一轮命中，等待反应。')).toBeInTheDocument()
    expect(screen.getByText('Guest Hero：距离落地 10 尺，羽落术剩余 8 轮。')).toBeInTheDocument()

    const portrait = container.querySelector('.hud-portrait')
    expect(portrait).toHaveTextContent('Guest Hero')
    expect(portrait).toHaveTextContent('5 / 18')
    expect(portrait).toHaveTextContent('移动 3/6')
    expect(screen.getByRole('listitem', { name: '动作 已用' })).toBeInTheDocument()

    expect(container.querySelector('.iso-unit.player.active')).toBeTruthy()
    expect(container.querySelector('.iso-unit.enemy.low')).toBeTruthy()
    expect(container.querySelector('[data-grid-key="10_6"] [data-entity-id="guest-char"]')).toBeTruthy()
    expect(container.querySelector('[data-grid-key="12_6"] [data-entity-id="enemy-1"]')).toBeTruthy()

    const prompt = await screen.findByRole('dialog', { name: /反应触发/ })
    expect(prompt).toHaveTextContent('训练假人 的攻击造成 7 点待处理伤害')
    expect(prompt).toHaveTextContent('攻击 17 vs AC15')
    expect(prompt).toHaveTextContent('HP 5 -> 0')
    expect(prompt).toHaveTextContent('Shield')
    expect(prompt).toHaveTextContent('不反应 HP 5 -> 0')
    expect(prompt).toHaveTextContent('使用后 HP 5 -> 5')
    expect(prompt).toHaveTextContent('可避免倒地')
  })

  it('resolves a restored Cutting Words damage reaction through the Combat page', async () => {
    const pendingReaction = {
      pending_reaction_id: 'reaction-1', combat_id: 'battle',
      trigger: 'incoming_attack',
      attacker_id: 'enemy-1',
      attacker_name: 'Training Dummy',
      target_id: 'enemy-1',
      reactor_character_id: 'char-1',
      reactor_name: 'Tester',
      incoming_damage: 8,
      target_hp_before_damage: 12,
      attack_roll: 18,
      player_ac: 14,
      available_reactions: [
        {
          id: 'cutting_words_damage',
          type: 'cutting_words_damage',
          name: 'Cutting Words: Damage',
          cost: 'reaction + Bardic Inspiration d8',
          die: 'd8',
          damage_roll_before: 8,
          effect: 'Roll d8 and subtract it from the damage roll (8 damage).',
        },
      ],
      options: [
        {
          type: 'cutting_words_damage',
          target_id: 'enemy-1',
          character_id: 'char-1',
          label: 'Cutting Words: Damage - Roll d8 and subtract it from the damage roll (8 damage).',
          die: 'd8',
        },
      ],
    }
    const pendingCombat = {
      ...combatFixture,
      turn_states: {
        ...combatFixture.turn_states,
        'char-1': {
          ...combatFixture.turn_states['char-1'],
          pending_attack_reaction: pendingReaction,
        },
      },
    }
    const resolvedCombat = {
      ...pendingCombat,
      turn_states: {
        ...pendingCombat.turn_states,
        'char-1': {
          ...combatFixture.turn_states['char-1'],
          reaction_used: true,
          movement_used: 0,
          movement_max: 6,
        },
      },
    }
    const reactionEffect = {
      cutting_words: {
        type: 'cutting_words',
        die: 'd8',
        roll: 3,
        uses_remaining: 1,
      },
      damage_roll_before: 8,
      damage_roll_after: 5,
      damage_prevented: 3,
      hp_restored: 3,
      class_resources: { bardic_inspiration_remaining: 1 },
    }
    let reactionSubmitted = false
    useReactionMock.mockImplementationOnce(async () => {
      reactionSubmitted = true
      return {
        action: 'reaction',
        dice_roll: { faces: 8, result: 3, rolls: [3], label: 'Cutting Words', count: 1 },
        reaction_type: 'cutting_words_damage',
        narration: "Tester's Cutting Words reduces the damage roll.",
        reaction_effect: reactionEffect,
        dice_result: {
          type: 'reaction',
          reaction_type: 'cutting_words_damage',
          ...reactionEffect,
        },
        turn_state: resolvedCombat.turn_states['char-1'],
        target_state: {
          target_id: 'char-1',
          target_name: 'Tester',
          hp_current: 7,
          hp_max: 12,
          class_resources: { bardic_inspiration_remaining: 1 },
        },
      }
    })
    getCombatMock.mockImplementation(() => Promise.resolve(
      reactionSubmitted ? resolvedCombat : pendingCombat,
    ))
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      player: {
        ...sessionFixture.player,
        char_class: 'Bard',
        level: 5,
        subclass: 'Lore',
        class_resources: { bardic_inspiration_remaining: 2 },
        derived: {
          ...sessionFixture.player.derived,
          subclass_effects: {
            cutting_words: true,
            bardic_inspiration_die: 'd8',
          },
        },
      },
    })

    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    const prompt = await screen.findByRole('dialog')
    expect(prompt).toHaveTextContent('Cutting Words: Damage')
    fireEvent.click(within(prompt).getByRole('button', { name: /Cutting Words: Damage/ }))

    await waitFor(() => {
      expect(rollDice3DMock).not.toHaveBeenCalled()
      expect(useReactionMock).toHaveBeenCalledWith(
        'sess-1',
        'cutting_words_damage',
        'enemy-1',
        'char-1',
        { pendingReactionId: 'reaction-1', combatId: 'battle' },
      )
    })

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(screen.getByText("Tester's Cutting Words reduces the damage roll.")).toBeInTheDocument()
      expect(screen.getByText('Cutting Words d8=3: damage 8 -> 5; prevented 3')).toBeInTheDocument()
      expect(screen.getByText('Tester HP 7')).toBeInTheDocument()
      expect(screen.getAllByLabelText(/反应已用/).length).toBeGreaterThan(0)
    })
  })

  it('clears a stale combat reaction prompt after dm_responded refresh', async () => {
    const pendingReaction = {
      trigger: 'incoming_attack',
      attacker_id: 'enemy-1',
      attacker_name: 'Training Dummy',
      target_id: 'char-1',
      reactor_character_id: 'char-1',
      incoming_damage: 7,
      target_hp_before_damage: 12,
      attack_roll: 17,
      player_ac: 14,
      available_reactions: [
        { type: 'shield', name: 'Shield', cost: '1st-level spell slot', damage_prevented: 7 },
      ],
    }
    const pendingCombat = {
      ...combatFixture,
      turn_states: {
        ...combatFixture.turn_states,
        'char-1': {
          ...combatFixture.turn_states['char-1'],
          pending_attack_reaction: pendingReaction,
        },
      },
    }
    const { pending_attack_reaction: _pending, ...clearedTurnState } = pendingCombat.turn_states['char-1']
    const clearedCombat = {
      ...pendingCombat,
      turn_states: {
        ...pendingCombat.turn_states,
        'char-1': clearedTurnState,
      },
    }
    getCombatMock
      .mockResolvedValueOnce(pendingCombat)
      .mockResolvedValueOnce(clearedCombat)
    getSessionMock.mockResolvedValue(sessionFixture)

    render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    const prompt = await screen.findByRole('dialog')
    expect(prompt).toHaveTextContent('Shield')

    await act(async () => {
      wsEvents.current?.({ type: 'dm_responded' })
    })

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    expect(getCombatMock.mock.calls.length).toBeGreaterThanOrEqual(2)
  })

  it('does not restore another player private reaction prompt from a redacted multiplayer refresh', async () => {
    wsConnectedMock.mockReturnValue(true)
    const redactedCombat = {
      ...combatFixture,
      current_turn_index: 1,
      turn_order: [
        { character_id: 'host-char', name: 'Host Hero', is_player: true, initiative: 18 },
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'enemy-1', name: 'Training Dummy', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'host-char': {
          ...combatFixture.entities['char-1'],
          id: 'host-char',
          name: 'Host Hero',
          hp_current: 12,
          hp_max: 12,
          ac: 16,
        },
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
          hp_current: 5,
          hp_max: 18,
          ac: 15,
        },
        'enemy-1': {
          ...combatFixture.entities['enemy-1'],
          name: 'Training Dummy',
        },
      },
      turn_states: {
        'host-char': { action_used: false, movement_used: 0, movement_max: 6, reaction_used: false },
        'guest-char': {
          action_used: true,
          movement_used: 3,
          movement_max: 6,
          reaction_used: false,
        },
      },
    }
    const hostSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        ...sessionFixture.player,
        id: 'host-char',
        name: 'Host Hero',
        hp_current: 12,
        hp_max: 12,
        derived: {
          ...sessionFixture.player.derived,
          hp_max: 12,
          ac: 16,
        },
      },
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      room_code: '234567',
      host_user_id: 'host-user',
      members: [
        { user_id: 'host-user', display_name: 'Host', character_id: 'host-char', is_online: true },
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'host-user', display_name: 'Host' }))
    window.dispatchEvent(new Event('user-changed'))
    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockResolvedValue(redactedCombat)
    getSessionMock.mockResolvedValue(hostSession)

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(container.querySelector('.hud-portrait')).toHaveTextContent('Host Hero')
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByText('Shield')).not.toBeInTheDocument()
  })

  it('simulates multiplayer combat clicks: observer waits, owner attacks on their turn', async () => {
    wsConnectedMock.mockReturnValue(true)
    const hostTurnCombat = {
      ...combatFixture,
      current_turn_index: 0,
      turn_order: [
        { character_id: 'host-char', name: 'Host Hero', is_player: true, initiative: 18 },
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'host-char': {
          id: 'host-char',
          name: 'Host Hero',
          is_enemy: false,
          hp_current: 12,
          hp_max: 12,
          ac: 16,
          char_class: 'Fighter',
        },
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
        },
      },
      entity_positions: {
        ...combatFixture.entity_positions,
        'host-char': { x: 4, y: 5 },
        'guest-char': { x: 5, y: 5 },
      },
      turn_states: {
        'host-char': { action_used: false, movement_used: 0, movement_max: 6 },
        'guest-char': { action_used: false, movement_used: 0, movement_max: 6 },
      },
    }
    const guestTurnCombat = {
      ...hostTurnCombat,
      current_turn_index: 1,
    }
    const guestSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        ...sessionFixture.player,
        id: 'guest-char',
        name: 'Guest Hero',
      },
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      room_code: '234567',
      members: [
        { user_id: 'host-user', display_name: 'Host', character_id: 'host-char', is_online: true },
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))

    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockResolvedValue(hostTurnCombat)
    getSessionMock.mockResolvedValue(guestSession)
    getSkillBarMock.mockResolvedValue({
      bar: [
        { k: 'atk', label: '攻击', glyph: 'A', cost: '动作', key: '1', kind: 'attack', available: true },
      ],
    })

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )
    const getAttackSlot = () => {
      const attackSlot = container.querySelector('.slot-key.attack')
      expect(attackSlot).toBeTruthy()
      return attackSlot
    }

    const endTurnButton = await screen.findByRole('button', { name: /结束回合/ })
    await waitFor(() => expect(endTurnButton).toBeDisabled())
    expect(await screen.findByText(/Host 在线 · 等待其完成回合/)).toBeInTheDocument()

    fireEvent.click(getAttackSlot())
    expect(attackRollMock).not.toHaveBeenCalled()
    fireEvent.click(endTurnButton)
    if (screen.queryByRole('button', { name: '确认结束回合' })) fireEvent.click(screen.getByRole('button', { name: '确认结束回合' }))
    expect(endTurnMock).not.toHaveBeenCalled()

    getCombatMock.mockResolvedValue(guestTurnCombat)
    await act(async () => {
      wsEvents.current?.({ type: 'combat_update', combat: guestTurnCombat })
    })
    await waitFor(() => expect(screen.getAllByText(/你的回合/).length).toBeGreaterThan(0))
    await waitFor(() => expect(screen.getByRole('button', { name: /结束回合/ })).not.toBeDisabled())

    const enemyChip = container.querySelector('.unit-chip.enemy')
    expect(enemyChip).toBeTruthy()
    fireEvent.click(enemyChip)
    await waitFor(() => {
      expect(container.querySelector('.target-card')).toHaveTextContent(guestTurnCombat.entities['enemy-1'].name)
    })
    fireEvent.click(getAttackSlot())
    fireEvent.click(screen.getByRole('button', { name: '继续：攻击' }))

    await waitFor(() => {
      expect(attackRollMock).toHaveBeenCalledWith('sess-1', expect.objectContaining({
        entity_id: 'guest-char', target_id: 'enemy-1', action_type: 'melee',
        expected_turn_token: '2:1:guest-char', combat_id: 'battle-1', request_id: expect.any(String),
      }))
    })

    await waitFor(() => {
      expect(damageRollMock).toHaveBeenCalledWith('sess-1', 'pa-1')
    }, { timeout: 3000 })
    expect(screen.getByText(/Longbow 弹药 -1，剩余 19/)).toBeInTheDocument()
  })

  it('lets the active combat owner Wake a magically sleeping opponent from the battlefield', async () => {
    wsConnectedMock.mockReturnValue(true)
    const enemy = { ...combatFixture.entities['enemy-1'], conditions: ['unconscious', 'prone'],
      condition_durations: { unconscious: 10, magical_sleep: { spell_name: 'Sleep' } } }
    const asleep = { ...combatFixture, entities: { ...combatFixture.entities, 'enemy-1': enemy },
      entity_positions: { ...combatFixture.entity_positions, 'enemy-1': { x: 6, y: 5 } } }
    const awake = { ...asleep, entities: { ...asleep.entities,
      'enemy-1': { ...enemy, conditions: ['prone'], condition_durations: {} } } }
    getCombatMock.mockImplementation(() => Promise.resolve(combatActionMock.mock.calls.length ? awake : asleep))
    getSkillBarMock.mockResolvedValue({
      bar: [{ k: 'help', label: '协助', glyph: '☉', cost: '动作', key: '4', kind: 'bonus', available: true }],
    })
    combatActionMock.mockResolvedValue({ action: 'wake', turn_state: { action_used: true } })
    render(<MemoryRouter initialEntries={['/combat/sess-1']}><Routes>
      <Route path="/combat/:sessionId" element={<Combat />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: /^协助：/ }))
    fireEvent.click(screen.getByRole('button', { name: '继续：协助' }))
    expect(screen.getByText('选择协助或唤醒目标')).toBeInTheDocument()
    const sleeper = await screen.findByRole('button', { name: /^唤醒 训练假人/ })
    fireEvent.click(sleeper)
    await waitFor(() => expect(combatActionMock).toHaveBeenCalledTimes(1))
    expect(combatActionMock).toHaveBeenCalledWith('sess-1', '唤醒', 'enemy-1', false, false, '2:0:char-1', 'battle-1')
    await waitFor(() => expect(screen.queryByRole('button', { name: /^唤醒 训练假人/ })).not.toBeInTheDocument())
  })

  it('lets the active combat owner Help an ally from the battlefield', async () => {
    wsConnectedMock.mockReturnValue(true)
    const helpCombat = {
      ...combatFixture,
      current_turn_index: 0,
      turn_order: [
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 16 },
        { character_id: 'ally-char', name: 'Ally Hero', is_player: true, initiative: 12 },
        { character_id: 'enemy-1', name: '训练假人', is_enemy: true, initiative: 8 },
      ],
      entities: {
        ...combatFixture.entities,
        'guest-char': {
          ...combatFixture.entities['char-1'],
          id: 'guest-char',
          name: 'Guest Hero',
        },
        'ally-char': {
          id: 'ally-char',
          name: 'Ally Hero',
          is_enemy: false,
          hp_current: 10,
          hp_max: 10,
          ac: 14,
        },
      },
      entity_positions: {
        'guest-char': { x: 4, y: 5 },
        'ally-char': { x: 5, y: 5 },
        'enemy-1': { x: 7, y: 5 },
      },
      turn_states: {
        'guest-char': { action_used: false, movement_used: 0, movement_max: 6 },
        'ally-char': { action_used: false, movement_used: 0, movement_max: 6 },
      },
    }
    const helpedCombat = {
      ...helpCombat,
      turn_states: {
        ...helpCombat.turn_states,
        'guest-char': { action_used: true, movement_used: 0, movement_max: 6 },
        'ally-char': { action_used: false, movement_used: 0, movement_max: 6, being_helped: true },
      },
    }
    const guestSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        ...sessionFixture.player,
        id: 'guest-char',
        name: 'Guest Hero',
      },
    }
    const room = {
      is_multiplayer: true,
      session_id: 'sess-1',
      room_code: '234567',
      members: [
        { user_id: 'guest-user', display_name: 'Guest', character_id: 'guest-char', is_online: true },
        { user_id: 'ally-user', display_name: 'Ally', character_id: 'ally-char', is_online: true },
      ],
    }

    localStorage.setItem('user', JSON.stringify({ user_id: 'guest-user', display_name: 'Guest' }))
    window.dispatchEvent(new Event('user-changed'))

    roomsGetMock.mockResolvedValue(room)
    getCombatMock.mockImplementation(() => (
      combatActionMock.mock.calls.length
        ? Promise.resolve(helpedCombat)
        : Promise.resolve(helpCombat)
    ))
    getSessionMock.mockResolvedValue(guestSession)
    getSkillBarMock.mockResolvedValue({
      bar: [
        { k: 'help', label: '协助', glyph: '☉', cost: '动作', key: '4', kind: 'bonus', available: true },
      ],
    })

    const { container } = render(
      <MemoryRouter initialEntries={['/combat/sess-1']}>
        <Routes>
          <Route path="/combat/:sessionId" element={<Combat />} />
        </Routes>
      </MemoryRouter>
    )

    const helpSlot = await waitFor(() => {
      const slot = container.querySelector('.slot-key.bonus')
      expect(slot).toBeTruthy()
      return slot
    })
    fireEvent.click(helpSlot)
    fireEvent.click(screen.getByRole('button', { name: '继续：协助' }))

    const allyToken = await waitFor(() => {
      const token = container.querySelector('.iso-unit.ally.help-target')
      expect(token).toBeTruthy()
      return token
    })
    fireEvent.click(allyToken.closest('.iso-cell'))

    await waitFor(() => {
      expect(combatActionMock).toHaveBeenCalledWith('sess-1', '协助', 'ally-char', false, false, '2:0:guest-char')
      expect(getCombatMock).toHaveBeenCalledTimes(2)
    })
  })
})
