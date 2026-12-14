/**
 * Adventure 渲染冒烟测试 —— 抓 hook 顺序错乱（TDZ ReferenceError）这类
 * **build 通过但 runtime 直接整页白屏**的灾难性 bug。
 *
 * 不验证业务正确性，只断言：组件能首次挂载且不抛任何错。
 * vitest 默认会让 console.error 不构成失败，所以这里手动 spy 它。
 *
 * 教训：Adventure.jsx 重构时如果把 useCallback 的 deps 数组里塞了
 * 某个还在 TDZ 的 const，render 阶段直接 ReferenceError —— 这种 bug
 * eslint 抓不到、build 抓不到、单测试单个 hook 也抓不到。只有"实际尝试
 * mount 整个组件"才能发现。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, cleanup, screen, waitFor, fireEvent, act, within } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

// ─── 把所有外部副作用模块 mock 到最小可用 ───────────────────

const {
  sessionFixture,
  actionMock,
  aiTakeoverMock,
  setCharacterControllerMock,
  selectEncounterTemplateMock,
  skillCheckMock,
  generateJournalMock,
  rollDice3DMock,
  getSessionMock,
  explorationReactionMock,
  pendingActionMock,
  retryableActionMock,
  recoverActionMock,
  roomsGetMock,
  wsConnectedMock,
  wsSendMock,
  wsEventHandlerRef,
  submitGroupActionMock,
  joinGroupMock,
  setGroupReadinessMock,
  characterPendingMock, characterRecoverMock, restoreCharacterPendingMock,
} = vi.hoisted(() => ({
  sessionFixture: {
    session_id:    'sess-1',
    save_name:     'Test',
    module_id:     'm1',
    module_name:   'Test Module',
    current_scene: '测试场景',
    combat_active: false,
    game_state:    {},
    player:        null,
    companions:    [],
    logs:          [],
    campaign_state: {},
    is_multiplayer: false,
  },
  actionMock: vi.fn(),
  aiTakeoverMock: vi.fn(),
  setCharacterControllerMock: vi.fn(),
  selectEncounterTemplateMock: vi.fn(),
  skillCheckMock: vi.fn(),
  generateJournalMock: vi.fn(),
  rollDice3DMock: vi.fn(),
  getSessionMock: vi.fn(),
  explorationReactionMock: vi.fn(),
  pendingActionMock: vi.fn(),
  retryableActionMock: vi.fn(),
  recoverActionMock: vi.fn(),
  roomsGetMock: vi.fn(),
  wsConnectedMock: vi.fn(),
  wsSendMock: vi.fn(),
  wsEventHandlerRef: { current: null },
  submitGroupActionMock: vi.fn(),
  joinGroupMock: vi.fn(),
  setGroupReadinessMock: vi.fn(),
  characterPendingMock: vi.fn(), characterRecoverMock: vi.fn(), restoreCharacterPendingMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    aiTurn: vi.fn(),
    longCastingView: vi.fn().mockResolvedValue({ known: false, casting: null }),
    explorationSleepView: vi.fn().mockResolvedValue({ slot_levels: [] }),
    pendingExplorationSleep: vi.fn().mockReturnValue(false),
    narrativeCantripView: vi.fn().mockResolvedValue({ spells: [] }),
    pendingNarrativeCantrip: vi.fn().mockReturnValue(false),
    explorationColorSprayView: vi.fn().mockResolvedValue({ slot_levels: [] }),
    pendingExplorationColorSpray: vi.fn().mockReturnValue(false),
    getSession: getSessionMock,
    shareWhisper: vi.fn(),
    useExplorationReaction: explorationReactionMock,
    pendingAction: pendingActionMock,
    retryableAction: retryableActionMock,
    recoverAction: recoverActionMock,
    action:     actionMock,
    aiTakeover: aiTakeoverMock,
    setCharacterController: setCharacterControllerMock,
    selectEncounterTemplate: selectEncounterTemplateMock,
    skillCheck: skillCheckMock,
    helpCheck: vi.fn(),
    reactToCheck: vi.fn(),
    rest:       vi.fn(),
    restHitDie: vi.fn(),
    saveCheckpoint:  vi.fn(),
    getCheckpoint:   vi.fn(),
    generateJournal: generateJournalMock,
  },
  charactersApi: { prepareSpells: vi.fn(), pendingCommand: characterPendingMock,
    recoverCommand: characterRecoverMock, restorePendingCommand: restoreCharacterPendingMock },
  roomsApi: {
    get: roomsGetMock,
    submitGroupAction: submitGroupActionMock,
    joinGroup: joinGroupMock,
    setGroupReadiness: setGroupReadinessMock,
  },
}))

vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: (_sessionId, onEvent) => {
    wsEventHandlerRef.current = onEvent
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
  JuiceAudio: { turn: vi.fn(), crit: vi.fn(), miss: vi.fn(), unlock: vi.fn(), click: vi.fn() },
  shake:      vi.fn(),
}))

import Adventure from '../Adventure'
import { gameApi } from '../../api/client'

const actionStreamCallbacks = expect.objectContaining({
  onStageCue: expect.any(Function),
  onNarrativeBeat: expect.any(Function),
})

function deferred() {
  let resolve
  const promise = new Promise(resolvePromise => { resolve = resolvePromise })
  return { promise, resolve }
}


describe('Adventure render smoke', () => {
  it('共享检定在同桌玩家页面恢复、协助、结算和喝彩，不授予投骰权', async () => {
    const check = { check_id: 'ceremony', phase: 'pending', check_type: '调查', dc: 14,
      actor_name: '阿兰', actor_character_id: 'other-char', actor_user_id: 'other' }
    const assist = { helper_character_name: '艾琳', reason: '为他举灯', applied_effect: 'granted_advantage' }
    wsConnectedMock.mockReturnValue(true)
    roomsGetMock.mockResolvedValue({ session_id: 'sess-1', is_multiplayer: true, session_revision: 10,
      current_speaker_user_id: 'other', members: [
        { user_id: 'me', character_id: 'char-1', display_name: '艾琳' },
        { user_id: 'other', character_id: 'other-char', display_name: '阿兰' },
      ] })
    getSessionMock.mockResolvedValue({ ...sessionFixture, is_multiplayer: true, session_revision: 10,
      game_state: { table_check_ceremony: check }, player: { id: 'char-1', name: '艾琳', hp_current: 8 } })
    gameApi.helpCheck.mockResolvedValue({ ...check, help_assist: assist, advantage: true })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const card = within(await screen.findByLabelText('同桌检定'))
    expect(screen.queryByText(/投掷 d20/)).toBeNull()
    fireEvent.change(card.getByLabelText('协助理由'), { target: { value: '为他举灯' } })
    const help = card.getByRole('button', { name: /上前协助/ })
    await waitFor(() => expect(help).toBeEnabled())
    fireEvent.click(help)
    expect(await card.findByText(/艾琳 已上前协助/)).toBeVisible()
    expect(gameApi.helpCheck).toHaveBeenCalledWith('sess-1', 'ceremony', 'char-1', '为他举灯')
    act(() => wsEventHandlerRef.current({ type: 'check_pending_ceremony', session_revision: 11, ...check,
      help_assist: assist, advantage: true }))
    act(() => wsEventHandlerRef.current({ ...check, type: 'dice_roll_ceremony', session_revision: 12,
      phase: 'resolved', help_assist: assist, d20: 18, other_roll: 3, total: 21, success: true }))
    expect(await card.findByText(/总值 21/)).toBeVisible()
    act(() => wsEventHandlerRef.current({ type: 'dice_reaction_updated', check_id: 'ceremony', reaction_version: 1,
      reactions: [{ user_id: 'other', display_name: '阿兰', emote: 'applause' }] }))
    expect(await card.findByText('阿兰 👏')).toBeVisible()
    expect(skillCheckMock).not.toHaveBeenCalled()
  })

  it('行动者保留投骰权并在协助到达时看见优势横幅', async () => {
    const check = { check_id: 'my-check', phase: 'pending', check_type: '调查', dc: 14,
      actor_name: '艾琳', actor_character_id: 'char-1', actor_user_id: 'me' }
    wsConnectedMock.mockReturnValue(true)
    roomsGetMock.mockResolvedValue({ session_id: 'sess-1', is_multiplayer: true, session_revision: 10,
      current_speaker_user_id: 'me', members: [{ user_id: 'me', character_id: 'char-1', display_name: '艾琳' }] })
    getSessionMock.mockResolvedValue({ ...sessionFixture, is_multiplayer: true, session_revision: 10,
      game_state: { table_check_ceremony: check, last_turn: { last_actor_user_id: 'me',
        needs_check: { ...check, required: true, character_id: 'char-1' } } },
      player: { id: 'char-1', name: '艾琳', hp_current: 8 } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const panel = within(await screen.findByLabelText('待处理技能检定'))
    await waitFor(() => expect(panel.getByRole('button', { name: /投掷 d20/ })).toBeEnabled())
    act(() => wsEventHandlerRef.current({ ...check, type: 'check_pending_ceremony', session_revision: 11,
      advantage: true, disadvantage: false,
      help_assist: { helper_character_name: '阿兰', reason: '遮住风口', applied_effect: 'granted_advantage' } }))
    expect(await panel.findByText(/阿兰 已上前协助/)).toHaveTextContent('已获得优势')
    expect(panel.getByRole('button', { name: /投掷 d20/ })).toBeEnabled()
    expect(skillCheckMock).not.toHaveBeenCalled()
  })

  const mapFixture = {
    current_location_id: 'gate',
    nodes: [{ id: 'gate', name: '城门', visited: true }, { id: 'well', name: '古井', discovered: true }],
    edges: [{ from: 'gate', to: 'well', locked: true, dc: 14 }],
  }
  const travelLabel = '尝试打通前往「古井」的通路'

  it('顶栏地图用原流式行动提交旅行，提交期间小地图不可重复发送', async () => {
    const response = deferred()
    getSessionMock.mockResolvedValue({ ...sessionFixture,
      player: { id: 'char-1', name: '旅人', hp_current: 8 }, game_state: { location_graph: mapFixture } })
    actionMock.mockImplementationOnce(() => response.promise)
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '地图' }))
    const map = screen.getByRole('document')
    fireEvent.click(within(map).getByRole('button', { name: travelLabel }))
    expect(screen.queryByRole('heading', { name: '羊皮卷地城图' })).not.toBeInTheDocument()
    expect(actionMock).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      character_id: 'char-1', action_text: travelLabel, action_source: 'human_input', idempotency_key: expect.any(String),
    }), actionStreamCallbacks)
    expect(screen.getByRole('button', { name: travelLabel })).toBeDisabled()
    await act(async () => response.resolve({ retryable: true }))
  })

  it.each([
    ['检定', { last_turn: { needs_check: { required: true, check_id: 'pending', check_type: '调查', dc: 14, character_id: 'char-1' } } }],
    ['探索反应', { pending_exploration_reaction: { reactor_character_id: 'char-1', id: 'reaction', spell_name: 'Shield' } }],
  ])('未完成%s时，地图和小地图均保留阅读能力', async (reason, pending) => {
    getSessionMock.mockResolvedValue({ ...sessionFixture, game_state: { location_graph: mapFixture, ...pending },
      player: { id: 'char-1', name: '旅人', hp_current: 8 } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const button = await screen.findByRole('button', { name: travelLabel })
    await waitFor(() => expect(button.title).toContain(reason))
    expect(button).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '展开羊皮全图' }))
    expect(within(screen.getByRole('document')).getByRole('button', { name: travelLabel })).toBeDisabled()
    expect(actionMock).not.toHaveBeenCalled()
  })

  it('非当前发言人即便在线也不能发起旅行', async () => {
    wsConnectedMock.mockReturnValue(true)
    roomsGetMock.mockResolvedValue({ session_id: 'sess-1', is_multiplayer: true,
      current_speaker_user_id: 'other', members: [
        { user_id: 'me', character_id: 'char-1', display_name: '我' },
        { user_id: 'other', character_id: 'char-2', display_name: '同伴' },
      ] })
    getSessionMock.mockResolvedValue({ ...sessionFixture, is_multiplayer: true, game_state: { location_graph: mapFixture },
      player: { id: 'char-1', name: '旅人', hp_current: 8 } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const button = await screen.findByRole('button', { name: travelLabel })
    await waitFor(() => expect(button.title).toContain('发言回合'))
    expect(button).toBeDisabled()
    expect(actionMock).not.toHaveBeenCalled()
  })

  it('不在场的角色可看图但不能发起旅行', async () => {
    getSessionMock.mockResolvedValue({ ...sessionFixture, game_state: { location_graph: mapFixture },
      player: { id: 'char-1', name: '旅人', hp_current: 8, presence: { present: false } } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const button = await screen.findByRole('button', { name: travelLabel })
    expect(button).toBeDisabled()
    expect(button.title).toMatch(/不在当前场景/)
    expect(actionMock).not.toHaveBeenCalled()
  })

  it('shows the solo director cue and drops a failed preview from the stage and log', async () => {
    const model = deferred()
    getSessionMock.mockResolvedValue({ ...sessionFixture, controlled_character_ids: ['char-1'],
      player: { id: 'char-1', name: '艾琳', char_class: 'Rogue', race: 'Human', level: 1, hp_current: 8 } })
    actionMock.mockImplementationOnce((_command, callbacks) => {
      callbacks.onStageCue({ actor_character_id: 'char-1', focus_speaker_name: '艾琳',
        cue_text: '测试场景 · 镜头转向艾琳' })
      return model.promise
    })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const input = await screen.findByLabelText('✎ 自由行动')
    fireEvent.change(input, { target: { value: '查看木门' } })
    fireEvent.click(screen.getByRole('button', { name: '发送自由行动' }))
    expect(await screen.findByText('✦ 导演场记')).toBeInTheDocument()
    const [, callbacks] = actionMock.mock.calls[0]
    act(() => callbacks.onNarrativeBeat({ beat_index: 0, narrative_so_far: '未提交的木门。' }))
    const stage = await screen.findByRole('button', { name: /剧场对白/ })
    fireEvent.click(stage)
    expect(await screen.findByText('⋯ 剧场推演中')).toBeInTheDocument()
    expect(screen.getByText('未提交的木门。')).toBeInTheDocument()
    await act(async () => model.resolve({ retryable: true }))
    expect(screen.queryByText('未提交的木门。')).not.toBeInTheDocument()
    expect(screen.queryByText('⋯ 剧场推演中')).not.toBeInTheDocument()
    expect(input).toHaveValue('查看木门')
    cleanup()
  })

  it('opens a public clue directly without generating an AI journal', async () => {
    getSessionMock.mockResolvedValue({ ...sessionFixture,
      campaign_state: { clues: [{ id: 'tracks', text: '脚印通往河岸。', visibility: 'public' }] } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '在卷宗中查看线索：脚印通往河岸。' }))
    expect(await screen.findByRole('heading', { name: '冒险卷宗' })).toBeInTheDocument()
    expect(document.activeElement).toHaveAttribute('data-journal-section', 'clues')
    expect(generateJournalMock).not.toHaveBeenCalled()
    cleanup()
  })
  it('recovers an initial load failure without trapping the player on a loading screen', async () => {
    getSessionMock.mockRejectedValueOnce(new Error('服务暂时不可用')).mockResolvedValue(sessionFixture)
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    expect(await screen.findByRole('alert')).toHaveTextContent('服务暂时不可用')
    fireEvent.click(screen.getByRole('button', { name: '重新载入' }))
    expect(await screen.findByRole('main', { name: '冒险主界面' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(actionMock).not.toHaveBeenCalled()
    cleanup()
  })
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    characterPendingMock.mockReturnValue(null)
    restoreCharacterPendingMock.mockResolvedValue(undefined)
    localStorage.setItem('user', JSON.stringify({ user_id: 'me', username: 'me', display_name: '我' }))
    getSessionMock.mockResolvedValue(sessionFixture)
    pendingActionMock.mockReturnValue(null)
    retryableActionMock.mockReturnValue(false)
    recoverActionMock.mockReset()
    wsEventHandlerRef.current = null
    wsConnectedMock.mockReturnValue(false)
    wsSendMock.mockReturnValue(false)
    roomsGetMock.mockRejectedValue(new Error('not multiplayer'))
    submitGroupActionMock.mockResolvedValue({})
    joinGroupMock.mockResolvedValue({})
    setGroupReadinessMock.mockResolvedValue({})
    selectEncounterTemplateMock.mockResolvedValue({
      template: { id: 'enc-yard', name: 'Construct Patrol' },
      location_graph: {},
    })
    rollDice3DMock.mockResolvedValue({ total: 10, rolls: [10] })
    skillCheckMock.mockResolvedValue({
      d20: 10,
      modifier: 1,
      total: 11,
      success: false,
      proficient: false,
    })
  })

  it('lets a multiplayer recipient focus and reveal a private whisper', async () => {
    const hero = { id: 'hero', name: '伊莉丝', hp_current: 12, hp_max: 12, char_class: 'Rogue' }
    const entry = { id: 'whisper-1', role: 'whisper', log_type: 'skill_whisper', content: '壁画内藏一道狭缝。',
      visibility: { scope: 'private', visible_to_user_ids: ['me'] },
      dice_result: { character_id: hero.id, character_name: hero.name, skill_label: '察觉', passive_score: 16 } }
    const initial = { ...sessionFixture, is_multiplayer: true, session_revision: 7,
      player: hero, controlled_character_ids: [hero.id], logs: [
        { id: 'dm-1', role: 'dm', log_type: 'narrative', content: '你走到壁画前。' }, entry,
      ] }
    const shared = { ...entry, visibility: { scope: 'party', shared_by_user_id: 'me' },
      dice_result: { ...entry.dice_result, shared: true } }
    getSessionMock.mockResolvedValue(initial)
    roomsGetMock.mockResolvedValue({ is_multiplayer: true, host_user_id: 'me', session_revision: 7, members: [] })
    gameApi.shareWhisper.mockImplementation(async () => {
      getSessionMock.mockResolvedValue({ ...initial, session_revision: 8, logs: [initial.logs[0], shared] })
      return { log: shared, session_revision: 8 }
    })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '✦ [察觉 · 伊莉丝 被动 16]' }))
    expect(screen.getByLabelText('当前焦点人物 伊莉丝')).toHaveAttribute('data-aura', 'whisper')
    fireEvent.click(screen.getByRole('button', { name: '向队友透露这条直觉' }))
    expect(await screen.findByText('已向全队透露')).toBeInTheDocument()
    expect(gameApi.shareWhisper).toHaveBeenCalledExactlyOnceWith('sess-1', 'whisper-1')
    expect(screen.queryByRole('button', { name: '向队友透露这条直觉' })).not.toBeInTheDocument()
    cleanup()
  })

  it('offers explicit AI exit recovery in adventure without submitting on mount', async () => {
    const key = 'ai-turn-command:me:sess-1'
    sessionStorage.setItem(key, JSON.stringify({ combat_id: 'old-battle', expected_turn_token: '1:0:ally' }))
    gameApi.aiTurn.mockResolvedValue({ combat_over: true, narration: '队友击倒守卫，战斗结束。' })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const confirm = await screen.findByRole('button', { name: '确认上次AI行动' })
    expect(gameApi.aiTurn).not.toHaveBeenCalled()
    expect(actionMock).not.toHaveBeenCalled()
    fireEvent.click(confirm)
    await screen.findByText(/队友击倒守卫，战斗结束/)
    expect(gameApi.aiTurn).toHaveBeenCalledExactlyOnceWith('sess-1', '1:0:ally', 'old-battle')
    expect(sessionStorage.getItem(key)).toBeNull()
    cleanup()
  })

  it.each(['rest', 'hit_die'])('restores the %s request in the real page without submitting on mount', async kind => {
    const hero = { id: 'hero', name: '骑士', race: 'Human', char_class: 'Fighter', level: 3,
      hp_current: 8, hp_max: 24, hit_dice_remaining: 1, derived: {} }
    const command = { kind, restType: 'long', restId: 'original-rest',
      payload: { request_id: 'original-request', expected_revision: 1, ...(kind === 'hit_die' ? { character_id: 'hero' } : {}) } }
    sessionStorage.setItem('rest-command:v1:sess-1:me', JSON.stringify({ version: 1, command, result: null }))
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero, session_revision: 99 })
    const member = { ...hero, character_id: 'hero', hit_dice_spent: 1, hit_die_rolls: [4], hit_dice_total: 3, conditions_removed: ['restrained'] }
    const api = kind === 'rest' ? gameApi.rest : gameApi.restHitDie
    api.mockResolvedValue(kind === 'rest' ? { rest_type: 'long', status: 'completed', elapsed_minutes: 480, characters: [member] } : member)
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const recovery = await screen.findByRole('status', { name: '休息操作恢复' })
    expect(api).not.toHaveBeenCalled()
    fireEvent.click(within(recovery).getByRole('button'))
    await waitFor(() => expect(screen.queryByRole('status', { name: '休息操作恢复' })).not.toBeInTheDocument())
    expect(api).toHaveBeenCalledWith('sess-1', kind === 'rest' ? 'long' : 'original-rest', command.payload)
    expect(screen.getByRole('status', { name: '休息结果' })).toHaveTextContent('解除 束缚')
    expect(screen.getByRole('status', { name: '休息结果' })).toHaveTextContent('剩余生命骰 1/3')
    cleanup()
  })


  it('restores the timed narrative in the main adventure and refreshes the final persisted outcome', async () => {
    const hero = { id: 'hero', name: 'Hero', char_class: 'Fighter', level: 1, hp_current: 12, derived: {} }
    const pending = { id: 'story-activity', character_id: 'hero', kind: 'narrative', remaining_seconds: 72 }
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero, pending_activity: pending, controlled_character_ids: ['hero'] })
    characterPendingMock.mockReturnValue(JSON.stringify({ path: 'narrative-activity', body: { activity_id: pending.id }, activity: pending }))
    characterRecoverMock.mockResolvedValue({ status: 'completed', character_snapshot: hero, pending_activity: null })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    expect(await screen.findByRole('region', { name: '进行中的活动' })).toBeInTheDocument()
    expect(screen.getByText(/还需 72 秒游戏时间/)).toBeInTheDocument()
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero, pending_activity: null, controlled_character_ids: ['hero'] })
    fireEvent.click(screen.getByRole('button', { name: '继续活动' }))
    await waitFor(() => expect(characterRecoverMock).toHaveBeenCalledWith('hero'))
    await waitFor(() => expect(screen.queryByRole('region', { name: '进行中的活动' })).not.toBeInTheDocument())
    expect(actionMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('shows a waiting notice instead of controls for another player’s timed narrative', async () => {
    const hero = { id: 'hero', name: 'Hero', char_class: 'Fighter', level: 1, hp_current: 12, derived: {} }
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero,
      pending_activity: { id: 'other', character_id: 'guest', kind: 'narrative', remaining_seconds: 72 }, controlled_character_ids: ['hero'] })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    expect(await screen.findByText(/请由该角色当前的控制者继续或停止/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '继续活动' })).not.toBeInTheDocument()
    expect(characterRecoverMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('能挂载且不抛 TDZ / hook 顺序错误', () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})

    expect(() => render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )).not.toThrow()

    // React 把 render 错误转成 console.error。如果 hook 顺序错或 TDZ
    // ReferenceError，会以 "The above error occurred in the <Adventure>"
    // 形式出现，这里检测一下。
    const errors = errSpy.mock.calls
      .map(c => c.join(' '))
      .filter(s => /ReferenceError|Cannot access|TypeError/.test(s))
    expect(errors).toEqual([])

    errSpy.mockRestore()
    cleanup()
  })

  it('blocks scene actions for a server-reported absent actor while keeping the character card available', async () => {
    const hero = { id: 'away', name: 'Absent hero', char_class: 'Fighter', level: 1, hp_current: 5,
      derived: { hp_max: 12 }, presence: { present: false, status: 'elsewhere' } }
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    expect(await screen.findByRole('button', { name: /Absent hero.*不在当前场景/ })).toBeEnabled()
    const next = screen.getByRole('button', { name: '继续推进当前场景' })
    expect(next).toBeDisabled()
    expect(screen.getByRole('button', { name: /发送自由行动/ })).toBeDisabled()
    fireEvent.click(next)
    expect(actionMock).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Open character sheet' })).toBeEnabled()
  })

  it('单人 Adventure 不探测多人 room 接口', async () => {
    const { container } = render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(getSessionMock).toHaveBeenCalledWith('sess-1')
    })
    const adventurePage = container.querySelector('.adventure-page')
    expect(adventurePage?.tagName).toBe('MAIN')
    expect(adventurePage).toHaveAttribute('aria-label', '冒险主界面')
    const actionArea = container.querySelector('.adventure-main-stack')
    expect(actionArea?.tagName).toBe('SECTION')
    expect(actionArea).toHaveAttribute('aria-label', '冒险行动区')
    expect(container.querySelector('.adventure-loading-shell')).not.toBeInTheDocument()
    expect(roomsGetMock).not.toHaveBeenCalled()

    cleanup()
  })

  it.each([false, true])('restores a pending action (known failure: %s) on reload and only unlocks after loading its current result', async retryable => {
    const pending = { session_id: 'sess-1', character_id: 'hero', action_text: '先救船', idempotency_key: 'saved-key' }
    pendingActionMock.mockReturnValue(JSON.stringify(pending))
    retryableActionMock.mockReturnValue(retryable)
    const hero = { id: 'hero', name: 'Hero', char_class: 'Fighter', level: 1, hp_current: 12, derived: {} }
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero,
      game_state: { last_turn: { player_choices: [{ text: '旧场景行动', tags: [] }] } } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const confirm = await screen.findByRole('button', { name: retryable ? '重试这次行动' : '确认上次行动结果' })
    expect(screen.getByRole('button', { name: /旧场景行动/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /发送自由行动/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Open rest menu' })).toBeDisabled()
    recoverActionMock.mockImplementation(async () => {
      getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero,
        game_state: { last_turn: { player_choices: [{ text: '已点灯，返回码头', tags: [] }] } } })
      pendingActionMock.mockReturnValue(null)
      retryableActionMock.mockReturnValue(false)
      window.dispatchEvent(new Event('adventure-action-change'))
      return { status: 'completed' }
    })
    fireEvent.click(confirm)
    expect(await screen.findByRole('button', { name: /已点灯，返回码头/ })).not.toBeDisabled()
    expect(screen.queryByRole('button', { name: '确认上次行动结果' })).not.toBeInTheDocument()
    expect(recoverActionMock).toHaveBeenCalledWith('sess-1')
    expect(actionMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('selects a second solo hero for actions and switches their controller', async () => {
    const hero = { id: 'hero', name: 'Hero', char_class: 'Fighter', race: 'Human', level: 1, hp_current: 12, hp_max: 12, derived: {} }
    const companion = { ...hero, id: 'scout', name: 'Scout' }
    const snapshot = { ...sessionFixture, player: hero, companions: [companion], controlled_character_ids: ['hero', 'scout'],
      game_state: { gameplay: { controllers: { hero: { kind: 'human' }, scout: { kind: 'human' } } } } }
    getSessionMock.mockResolvedValue(snapshot)
    actionMock.mockResolvedValue({ type: 'exploration', narrative: '', needs_check: { required: false } })
    setCharacterControllerMock.mockResolvedValue({})
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    fireEvent.change(await screen.findByRole('combobox', { name: '行动角色' }), { target: { value: 'scout' } })
    fireEvent.change(screen.getByLabelText('✎ 自由行动'), { target: { value: 'Scout examines the door' } })
    fireEvent.click(screen.getByRole('button', { name: '发送自由行动' }))
    await waitFor(() => expect(actionMock).toHaveBeenCalledWith(expect.objectContaining({ character_id: 'scout' }), actionStreamCallbacks))
    fireEvent.click(screen.getByText('角色托管设置'))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Scout：交给 AI' })).not.toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Scout：交给 AI' }))
    await waitFor(() => expect(setCharacterControllerMock).toHaveBeenCalledWith('sess-1', 'scout', 'ai'))
    cleanup()
  })

  it.each([['terminal', false], ['next human Counterspell', true]])(
    'keeps the controller refresh on the %s result without submitting a Counterspell',
    async (_outcome, withSuccessor) => {
      const presenter = { id: 'hero', name: '岚', char_class: 'Wizard', hp_current: 18, derived: { hp_max: 18 } }
      const nextCaster = { ...presenter, id: 'apprentice', name: '晴' }
      const offer = { spell_slot_level: 3, label: '反制法术（3环）', cost: '反应 + 3环法术位' }
      const pending = { id: 'already-paid-counter-old', type: 'counterspell', reactor_character_id: presenter.id,
        reactor_character_name: presenter.name, context: '原反制选择：已支付的瞬时法术。', options: [offer] }
      const next = { ...pending, id: 'already-paid-counter-next', reactor_character_id: nextCaster.id,
        reactor_character_name: nextCaster.name, context: '下一位真人反制：已支付的瞬时法术。' }
      const initial = { ...sessionFixture, session_revision: 17, is_multiplayer: !withSuccessor, player: presenter,
        companions: withSuccessor ? [nextCaster] : [],
        controlled_character_ids: withSuccessor ? [presenter.id, nextCaster.id] : [presenter.id],
        game_state: { pending_exploration_reaction: pending, gameplay: { controllers: { hero: { kind: 'human' } } } } }
      const current = { ...initial, session_revision: 18, controlled_character_ids: withSuccessor ? [nextCaster.id] : [],
        game_state: { pending_exploration_reaction: withSuccessor ? next : null,
          gameplay: { controllers: { hero: { kind: 'ai' } } } } }
      const room = { session_id: 'sess-1', session_revision: 17, is_multiplayer: true, room_code: '234567',
        current_speaker_user_id: 'me', active_group_id: 'main',
        members: [{ user_id: 'me', display_name: 'Me', character_id: presenter.id, is_online: true }],
        party_groups: [{ id: 'main', name: 'Main', location: 'Gatehouse', member_user_ids: ['me'] }] }
      wsConnectedMock.mockReturnValue(!withSuccessor)
      roomsGetMock.mockResolvedValue(room)
      getSessionMock.mockResolvedValue(initial)
      setCharacterControllerMock.mockImplementationOnce(async () => {
        getSessionMock.mockResolvedValue(current)
        roomsGetMock.mockResolvedValue({ ...room, session_revision: 18 })
        return { character_id: presenter.id, controller: { kind: 'ai' }, session_revision: 18 }
      })
      const page = <MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
        <Route path="/adventure/:sessionId" element={<Adventure />} />
      </Routes></MemoryRouter>
      const view = render(page)
      const role = { name: '反制法术' }
      expect(await screen.findByRole('dialog', role)).toHaveTextContent(pending.context)
      fireEvent.click(screen.getByText('角色托管设置'))
      const delegate = screen.getByRole('button', { name: '岚：交给 AI' })
      await waitFor(() => expect(delegate).toBeEnabled())

      const stale = deferred()
      if (!withSuccessor) {
        const reads = getSessionMock.mock.calls.length
        getSessionMock.mockReturnValueOnce(stale.promise)
        await act(async () => wsEventHandlerRef.current({
          type: 'gameplay_updated', reason: 'earlier-update', event_id: 'earlier-get', session_revision: 17,
        }))
        expect(getSessionMock).toHaveBeenCalledTimes(reads + 1)
      }
      fireEvent.click(delegate)
      await waitFor(() => expect(screen.getByRole('button', { name: '岚：收回控制' })).toBeEnabled())
      expect(setCharacterControllerMock.mock.calls).toEqual([['sess-1', presenter.id, 'ai']])
      const expectCurrentPrompt = () => {
        if (withSuccessor) {
          const dialog = screen.getByRole('dialog', role)
          expect(dialog).toHaveTextContent(next.context)
          expect(dialog).not.toHaveTextContent(pending.context)
          expect(within(dialog).getByRole('button', { name: /^反制法术（3环）/ })).toBeEnabled()
        } else {
          expect(screen.queryByRole('dialog', role)).not.toBeInTheDocument()
        }
      }
      expectCurrentPrompt()
      if (!withSuccessor) {
        const reads = getSessionMock.mock.calls.length
        await act(async () => stale.resolve(initial))
        expectCurrentPrompt()
        await act(async () => wsEventHandlerRef.current({ type: 'exploration_reaction_prompt', event_id: 'earlier-offer',
          session_revision: 17, prompt: pending }))
        expectCurrentPrompt()
        expect(getSessionMock).toHaveBeenCalledTimes(reads)
      }
      expect(explorationReactionMock).not.toHaveBeenCalled()
      expect(actionMock).not.toHaveBeenCalled()
      view.unmount()
      render(page)
      await screen.findByRole('main', { name: '冒险主界面' })
      await waitFor(expectCurrentPrompt)
      expect(explorationReactionMock).not.toHaveBeenCalled()
      cleanup()
    },
  )

  it('keeps an absent hero viewable and allows switching to a present hero to act', async () => {
    const hero = { id: 'hero', name: 'Absent hero', char_class: 'Fighter', race: 'Human', level: 1,
      hp_current: 12, hp_max: 12, derived: {}, class_resources: { world_presence: { status: 'departed', reason: 'banishment' } } }
    const companion = { ...hero, id: 'scout', name: 'Present scout', class_resources: {} }
    getSessionMock.mockResolvedValue({ ...sessionFixture, player: hero, companions: [companion],
      controlled_character_ids: ['hero', 'scout'], game_state: {
        gameplay: { controllers: { hero: { kind: 'human' }, scout: { kind: 'human' } } },
        last_turn: { player_choices: [{ text: 'Inspect the door', tags: [] }] },
      } })
    actionMock.mockResolvedValue({ type: 'exploration', narrative: '', needs_check: { required: false } })
    render(<MemoryRouter initialEntries={['/adventure/sess-1']}><Routes>
      <Route path="/adventure/:sessionId" element={<Adventure />} />
    </Routes></MemoryRouter>)
    const selector = await screen.findByRole('combobox', { name: '行动角色' })
    expect(selector).not.toBeDisabled()
    expect(screen.getByRole('button', { name: /Inspect the door/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /发送自由行动/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Absent hero，Absent hero HP/ })).not.toBeDisabled()
    expect(actionMock).not.toHaveBeenCalled()
    fireEvent.change(selector, { target: { value: 'scout' } })
    expect(screen.queryByRole('button', { name: /Inspect the door/ })).not.toBeInTheDocument()
    expect(screen.getByLabelText('✎ 自由行动')).not.toBeDisabled()
    fireEvent.change(screen.getByLabelText('✎ 自由行动'), { target: { value: 'The scout inspects the door' } })
    fireEvent.click(screen.getByRole('button', { name: '发送自由行动' }))
    await waitFor(() => expect(actionMock).toHaveBeenCalledWith(expect.objectContaining({ character_id: 'scout' }), actionStreamCallbacks))
    cleanup()
  })

  it('clears a stale exploration reaction prompt after multiplayer reconnect refresh', async () => {
    const pendingPrompt = {
      type: 'feather_fall',
      reactor_character_id: 'char-1',
      reactor_character_name: 'Mara Quickstep',
      target_character_id: 'char-2',
      target_character_name: 'Smoke Sentinel',
      trap_name: 'Gatehouse drop shaft',
      damage_prevented: 6,
      available_reactions: [{
        type: 'feather_fall',
        slot_level: '1st',
        damage_prevented: 6,
      }],
      options: [{ type: 'feather_fall', label: 'Cast Feather Fall' }],
      can_decline: true,
    }
    const roomSnapshot = {
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'main',
      members: [
        { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true },
      ],
      party_groups: [{ id: 'main', name: 'Main', location: 'Gatehouse', member_user_ids: ['me'] }],
      pending_actions_by_group: { main: [] },
      group_readiness: { main: {} },
    }
    const baseMultiplayerSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Mara Quickstep',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
      companions: [],
    }
    getSessionMock
      .mockResolvedValueOnce({
        ...baseMultiplayerSession,
        game_state: { pending_exploration_reaction: pendingPrompt },
      })
      .mockResolvedValueOnce({
        ...baseMultiplayerSession,
        game_state: {},
      })
    roomsGetMock.mockResolvedValue(roomSnapshot)
    wsConnectedMock.mockReturnValue(false)

    const view = render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByRole('dialog', { name: 'Feather Fall' })).toBeInTheDocument()

    wsConnectedMock.mockReturnValue(true)
    view.rerender(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(getSessionMock).toHaveBeenCalledTimes(2)
    })
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Feather Fall' })).not.toBeInTheDocument()
    })

    cleanup()
  })

  it('clears a stale exploration reaction prompt after dm_responded refresh', async () => {
    const pendingPrompt = {
      type: 'feather_fall',
      reactor_character_id: 'char-1',
      reactor_character_name: 'Mara Quickstep',
      target_character_id: 'char-2',
      target_character_name: 'Smoke Sentinel',
      trap_name: 'Gatehouse drop shaft',
      damage_prevented: 6,
      available_reactions: [{
        type: 'feather_fall',
        slot_level: '1st',
        damage_prevented: 6,
      }],
      options: [{ type: 'feather_fall', label: 'Cast Feather Fall' }],
      can_decline: true,
    }
    const roomSnapshot = {
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'main',
      members: [
        { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true },
        { user_id: 'u2', display_name: 'Ally', character_id: 'char-2', is_online: true },
      ],
      party_groups: [{ id: 'main', name: 'Main', location: 'Gatehouse', member_user_ids: ['me', 'u2'] }],
      pending_actions_by_group: { main: [] },
      group_readiness: { main: {} },
    }
    const baseMultiplayerSession = {
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Mara Quickstep',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
      companions: [],
    }
    getSessionMock
      .mockResolvedValueOnce({
        ...baseMultiplayerSession,
        game_state: { pending_exploration_reaction: pendingPrompt },
      })
      .mockResolvedValueOnce({
        ...baseMultiplayerSession,
        game_state: {},
      })
    roomsGetMock.mockResolvedValue(roomSnapshot)
    wsConnectedMock.mockReturnValue(true)

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByRole('dialog', { name: 'Feather Fall' })).toBeInTheDocument()
    await waitFor(() => {
      expect(wsEventHandlerRef.current).toEqual(expect.any(Function))
    })

    await act(async () => {
      wsEventHandlerRef.current({
        type: 'dm_responded',
        by_user_id: 'u2',
        action_type: 'exploration',
        narrative: 'The table sees the resolved fall.',
        companion_reactions: '',
        dice_display: [],
        combat_triggered: false,
        combat_ended: false,
      })
    })

    await waitFor(() => {
      expect(getSessionMock).toHaveBeenCalledTimes(2)
    })
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Feather Fall' })).not.toBeInTheDocument()
    })

    cleanup()
  })

  it('applies a duplicated revisioned dm_responded event only once', async () => {
    const roomSnapshot = {
      session_id: 'sess-1',
      session_revision: 7,
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      members: [
        { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true },
        { user_id: 'u2', display_name: 'Ally', character_id: 'char-2', is_online: true },
      ],
      party_groups: [{ id: 'main', member_user_ids: ['me', 'u2'] }],
      pending_actions_by_group: { main: [] },
      group_readiness: { main: {} },
    }
    const multiplayerSession = {
      ...sessionFixture,
      session_revision: 7,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Mara Quickstep',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
      companions: [],
    }
    getSessionMock
      .mockResolvedValueOnce(multiplayerSession)
      .mockResolvedValue({ ...multiplayerSession, session_revision: 8 })
    roomsGetMock.mockResolvedValue(roomSnapshot)
    wsConnectedMock.mockReturnValue(true)

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => expect(wsEventHandlerRef.current).toEqual(expect.any(Function)))
    await waitFor(() => expect(getSessionMock).toHaveBeenCalledTimes(1))

    const event = {
      type: 'dm_responded',
      event_id: 'dm-response-8',
      session_revision: 8,
      by_user_id: 'u2',
      action_type: 'exploration',
      narrative: 'One committed answer reaches the table.',
      companion_reactions: '',
      dice_display: [],
      combat_triggered: false,
      combat_ended: false,
    }
    await act(async () => {
      wsEventHandlerRef.current(event)
      await Promise.resolve()
    })

    await waitFor(() => expect(getSessionMock).toHaveBeenCalledTimes(2))
    const theatre = await screen.findByRole('button', { name: /DM剧场对白/ })
    fireEvent.click(theatre)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /DM剧场对白/ })).toHaveAccessibleName(/点击继续/)
    })
    fireEvent.click(screen.getByRole('button', { name: /DM剧场对白/ }))
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /DM剧场对白/ })).not.toBeInTheDocument()
    })

    await act(async () => {
      wsEventHandlerRef.current(event)
      await Promise.resolve()
    })

    expect(screen.queryByRole('button', { name: /DM剧场对白/ })).not.toBeInTheDocument()
    expect(getSessionMock).toHaveBeenCalledTimes(2)

    cleanup()
  })

  it('点击带 skill_check 的选项时进入前端检定流程', async () => {
    actionMock.mockResolvedValueOnce({ narrative: '', player_choices: [], needs_check: { required: true, check_id: 'check-preview', check_type: '察觉', dc: 12, character_id: 'char-1', context: '仔细辨认暗纹' } })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [{
            text: '仔细辨认暗纹',
            skill_check: true,
            tags: [{ kind: 'perception', label: '察觉', dc: 12 }],
          }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: {
          hp_max: 10,
          proficiency_bonus: 2,
          ability_modifiers: { wis: 1 },
        },
        proficient_skills: [],
      },
    })

    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByRole('button', { name: /仔细辨认暗纹/ })
    fireEvent.click(screen.getByRole('button', { name: /仔细辨认暗纹/ }))

    await waitFor(() => {
      expect(screen.getByText(/察觉检定 · DC 12/)).toBeInTheDocument()
    })

    expect(errSpy.mock.calls.map(c => c.join(' ')).join('\n')).not.toMatch(/KIND_TO_SKILL_ZH|ReferenceError/)
    errSpy.mockRestore()
    cleanup()
  })

  it('技能检定成功后把结果和原始选择作为系统行动回传给 DM', async () => {
    rollDice3DMock.mockResolvedValue({ total: 18, rolls: [18] })
    skillCheckMock.mockResolvedValue({
      check_id: 'check-success',
      d20: 18,
      modifier: 2,
      total: 20,
      success: true,
      proficient: true,
    })
    actionMock.mockResolvedValue({
      type: 'exploration',
      narrative: '你辨认出暗纹是古老的封印符号。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    actionMock.mockResolvedValueOnce({ narrative: '', player_choices: [], needs_check: { required: true, check_id: 'check-success', check_type: '察觉', dc: 12, character_id: 'char-1', context: '仔细辨认暗纹' } })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [{
            text: '仔细辨认暗纹',
            skill_check: true,
            tags: [{ kind: 'perception', label: '察觉', dc: 12 }],
          }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: {
          hp_max: 10,
          proficiency_bonus: 2,
          ability_modifiers: { wis: 2 },
        },
        proficient_skills: ['察觉'],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByRole('button', { name: /仔细辨认暗纹/ })
    fireEvent.click(screen.getByRole('button', { name: /仔细辨认暗纹/ }))
    fireEvent.click(await screen.findByRole('button', { name: /投掷 d20/ }))

    await waitFor(() => {
      expect(skillCheckMock).toHaveBeenCalledWith({
        session_id: 'sess-1',
        character_id: 'char-1',
        check_id: 'check-success',
      })
    })
    await waitFor(() => {
      expect(actionMock).toHaveBeenCalledWith(expect.objectContaining({
        session_id: 'sess-1',
        action_source: 'system_action',
        action_text: expect.stringContaining('察觉检定 成功'),
        resolution_id: 'check-success',
      }), actionStreamCallbacks)
    }, { timeout: 1500 })
    const payload = actionMock.mock.calls.find(([call]) => call.resolution_id === 'check-success')[0]
    expect(payload.action_text).toContain('20 vs DC12')
    expect(payload.action_text).toContain('我的行动："仔细辨认暗纹"')

    cleanup()
  })

  it('技能检定失败后也会把失败结果作为系统行动回传给 DM', async () => {
    rollDice3DMock.mockResolvedValue({ total: 4, rolls: [4] })
    skillCheckMock.mockResolvedValue({
      check_id: 'check-failure',
      d20: 4,
      modifier: 1,
      total: 5,
      success: false,
      proficient: false,
    })
    actionMock.mockResolvedValue({
      type: 'exploration',
      narrative: '暗纹像是普通磨损，你没能看出更多。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    actionMock.mockResolvedValueOnce({ narrative: '', player_choices: [], needs_check: { required: true, check_id: 'check-failure', check_type: '调查', dc: 14, character_id: 'char-1', context: '翻找潮湿的账本' } })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [{
            text: '翻找潮湿的账本',
            skill_check: true,
            check_type: '调查',
            dc: 14,
          }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: {
          hp_max: 10,
          proficiency_bonus: 2,
          ability_modifiers: { int: 1 },
        },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByRole('button', { name: /翻找潮湿的账本/ })
    fireEvent.click(screen.getByRole('button', { name: /翻找潮湿的账本/ }))
    fireEvent.click(await screen.findByRole('button', { name: /投掷 d20/ }))

    await waitFor(() => {
      expect(actionMock).toHaveBeenCalledWith(expect.objectContaining({
        session_id: 'sess-1',
        action_source: 'system_action',
        action_text: expect.stringContaining('调查检定 失败'),
        resolution_id: 'check-failure',
      }), actionStreamCallbacks)
    }, { timeout: 1500 })
    const payload = actionMock.mock.calls.find(([call]) => call.resolution_id === 'check-failure')[0]
    expect(payload.action_text).toContain('5 vs DC14')
    expect(payload.action_text).toContain('我的行动："翻找潮湿的账本"')

    cleanup()
  })

  it('刷新 Adventure 后恢复单人日志、选项和待检定状态', async () => {
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      logs: [
        { id: 'log-1', role: 'dm', log_type: 'narrative', content: '石门后传来低沉回声。' },
        { id: 'log-2', role: 'player', log_type: 'narrative', content: '我靠近石门。' },
      ],
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [
            { text: '继续聆听门后的声音', tags: [] },
          ],
          needs_check: {
            required: true,
            check_type: '察觉',
            dc: 13,
            context: '辨认门后声音',
          },
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: {
          hp_max: 10,
          proficiency_bonus: 2,
          ability_modifiers: { wis: 1 },
        },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByText('石门后传来低沉回声。')).toBeInTheDocument()
    expect(screen.getByText(/我靠近石门。/)).toBeInTheDocument()
    expect(screen.getByText(/察觉检定 · DC 13/)).toBeInTheDocument()
    expect(screen.getByText('辨认门后声音')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /继续聆听门后的声音/ })).not.toBeInTheDocument()

    cleanup()
  })

  it('replays the exact saved exploration Subtle Counterspell from the adventure page', async () => {
    const choice = { id: 'world-counter', type: 'counterspell', reactor_character_id: 'char-1', reactor_character_name: '术士',
      options: [{ spell_slot_level: 3, label: '反制法术（3环）', cost: '反应 + 3环法术位' },
        { spell_slot_level: 3, label: '精妙反制法术（3环）', metamagic: 'subtle', cost: '反应 + 3环法术位 + 1点术法点' }] }
    const game = { ...sessionFixture,
      player: { id: 'char-1', name: '术士', hp_current: 20, char_class: 'Sorcerer', derived: { hp_max: 20 } },
      game_state: { pending_exploration_reaction: choice } }
    getSessionMock.mockResolvedValue(game)
    explorationReactionMock.mockRejectedValueOnce(new TypeError('Failed to fetch')).mockImplementationOnce(async () => {
      getSessionMock.mockResolvedValue({ ...game, game_state: {} })
      return { exploration_reaction_prompt: null }
    })
    const page = <MemoryRouter initialEntries={['/adventure/sess-1']}>
      <Routes><Route path="/adventure/:sessionId" element={<Adventure />} /></Routes>
    </MemoryRouter>
    const first = render(page)
    const dialog = await screen.findByRole('dialog', { name: '反制法术' })
    expect(within(dialog).getByRole('button', { name: /^反制法术（3环）/ })).toBeEnabled()
    fireEvent.click(within(dialog).getByRole('button', { name: /^精妙反制法术（3环）/ }))
    await waitFor(() => expect(screen.getByRole('button', { name: '重试上次探索选择' })).toBeEnabled())
    const original = ['sess-1', 'counterspell', 'char-1', 'world-counter', { spellSlotLevel: 3, metamagic: 'subtle' }]
    expect(explorationReactionMock.mock.calls).toEqual([original])
    first.unmount()
    render(page)
    const retry = await screen.findByRole('dialog', { name: '确认上次探索选择' })
    fireEvent.click(within(retry).getByRole('button', { name: '重试上次探索选择' }))
    await waitFor(() => expect(explorationReactionMock.mock.calls).toEqual([original, original]))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认上次探索选择' })).not.toBeInTheDocument())
    expect(actionMock).not.toHaveBeenCalled()
    cleanup()
  })

  it('刷新多人 Adventure 后恢复房间发言权和分队待处理意图', async () => {
    wsConnectedMock.mockReturnValue(true)
    roomsGetMock.mockResolvedValue({
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'other',
      active_group_id: 'alley',
      members: [
        { user_id: 'me', display_name: '我', character_id: 'char-1', character_name: 'Tester', is_online: true },
        { user_id: 'other', display_name: '队友', character_id: 'char-2', character_name: 'Ally', is_online: true },
      ],
      party_groups: [
        { id: 'alley', name: '后巷组', location: '酒馆后巷', member_user_ids: ['me', 'other'] },
      ],
      pending_actions_by_group: {
        alley: [{ user_id: 'me', display_name: '我', text: '我检查仓库门锁。' }],
      },
      group_readiness: {
        alley: { me: 'ready', other: 'drafting' },
      },
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      is_multiplayer: true,
      game_state: {
        last_turn: {
          last_actor_user_id: 'other',
          player_choices: [{ text: '队友可见的选择', tags: [] }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
      logs: [
        { id: 'log-1', role: 'dm', log_type: 'narrative', content: '分队停在后巷。' },
      ],
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByText(/等待 队友 发言/)).toBeInTheDocument()
    expect(screen.getByText('同步在线')).toBeInTheDocument()
    expect(screen.getByTitle('当前发言者：队友，角色：Ally')).toHaveTextContent('发言 队友 / Ally · 在线')
    expect(screen.getAllByText('后巷组').length).toBeGreaterThan(0)
    expect(screen.getByText(/我检查仓库门锁。/)).toBeInTheDocument()
    expect(screen.getByText(/我 · 已确认/)).toBeInTheDocument()
    expect(screen.getByPlaceholderText(/先写下行动草稿/)).not.toBeDisabled()
    expect(screen.getByRole('button', { name: /发送自由行动/ })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /队友可见的选择/ })).not.toBeInTheDocument()

    cleanup()
  })

  it('点击 DM 生成的普通选项时带 ai_generated_choice 来源', async () => {
    actionMock.mockResolvedValue({
      type: 'exploration',
      narrative: '你靠近墙面，符文在微光里泛起冷色。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [{
            text: '伸手触碰低处的符文',
            tags: [],
          }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: {
          hp_max: 10,
          proficiency_bonus: 2,
          ability_modifiers: { int: 3 },
        },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByRole('button', { name: /伸手触碰低处的符文/ })
    fireEvent.click(screen.getByRole('button', { name: /伸手触碰低处的符文/ }))

    await waitFor(() => {
      expect(actionMock).toHaveBeenCalledWith(expect.objectContaining({
        session_id: 'sess-1',
        action_text: '伸手触碰低处的符文',
        action_source: 'ai_generated_choice',
      }), actionStreamCallbacks)
    })

    cleanup()
  })

  it('多人当前发言者提交时只发送主行动，分队聚合交给后端', async () => {
    wsConnectedMock.mockReturnValue(true)
    actionMock.mockResolvedValue({
      type: 'exploration',
      narrative: 'DM 汇总了分队行动。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    roomsGetMock.mockResolvedValue({
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'alley',
      members: [
        { user_id: 'me', display_name: '我', character_id: 'char-1', is_online: true },
        { user_id: 'u2', display_name: '队友', character_id: 'char-2', is_online: true },
      ],
      party_groups: [
        { id: 'alley', name: '后巷组', location: '酒馆后巷', member_user_ids: ['me', 'u2'] },
      ],
      pending_actions_by_group: {
        alley: [{ user_id: 'u2', display_name: '队友', text: '我检查仓库门锁。' }],
      },
      group_readiness: {
        alley: { me: 'drafting', u2: 'ready' },
      },
    })
    setGroupReadinessMock.mockResolvedValue({
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'alley',
      members: [
        { user_id: 'me', display_name: '我', character_id: 'char-1', is_online: true },
        { user_id: 'u2', display_name: '队友', character_id: 'char-2', is_online: true },
      ],
      party_groups: [
        { id: 'alley', name: '后巷组', location: '酒馆后巷', member_user_ids: ['me', 'u2'] },
      ],
      pending_actions_by_group: {
        alley: [{ user_id: 'u2', display_name: '队友', text: '我检查仓库门锁。' }],
      },
      group_readiness: {
        alley: { me: 'ready', u2: 'ready' },
      },
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/你是当前发言者 · DM 会汇总本分队 1 条意图/)
    expect(screen.getByText(/队友 · 已确认/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /我已确认/ }))
    await waitFor(() => {
      expect(setGroupReadinessMock).toHaveBeenCalledWith('sess-1', 'alley', 'ready')
    })

    fireEvent.change(screen.getByPlaceholderText(/描述你的行动/), {
      target: { value: '我撬开后门。' },
    })
    fireEvent.click(screen.getByRole('button', { name: /发送/ }))

    await waitFor(() => {
      expect(actionMock).toHaveBeenCalledWith(expect.objectContaining({
        session_id: 'sess-1',
        action_text: '我撬开后门。',
        action_source: 'human_input',
      }), actionStreamCallbacks)
    })
    const payload = actionMock.mock.calls[0][0]
    expect(payload.idempotency_key).toEqual(expect.any(String))
    expect(payload.action_text).not.toContain('队友意图')

    cleanup()
  })

  it('reloads multiplayer group mutation responses through the guarded room loader', async () => {
    wsConnectedMock.mockReturnValue(true)
    const roomBase = {
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'alley',
      members: [
        { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true },
        { user_id: 'u2', display_name: 'Ally', character_id: 'char-2', is_online: true },
      ],
      pending_actions_by_group: { alley: [] },
      group_readiness: { alley: { me: 'drafting', u2: 'ready' } },
    }
    roomsGetMock
      .mockResolvedValueOnce({
        ...roomBase,
        session_revision: 8,
        party_groups: [{ id: 'alley', name: 'Current Group', location: 'Hall', member_user_ids: ['me', 'u2'] }],
      })
      .mockResolvedValueOnce({
        ...roomBase,
        session_revision: 9,
        party_groups: [{ id: 'alley', name: 'Refreshed Group', location: 'Hall', member_user_ids: ['me', 'u2'] }],
        group_readiness: { alley: { me: 'ready', u2: 'ready' } },
      })
    setGroupReadinessMock.mockResolvedValue({
      ...roomBase,
      session_revision: 7,
      party_groups: [{ id: 'alley', name: 'Stale Mutation Group', location: 'Hall', member_user_ids: ['me', 'u2'] }],
      group_readiness: { alley: { me: 'ready', u2: 'ready' } },
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      session_revision: 8,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findAllByText('Current Group')).not.toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '我已确认' }))

    await waitFor(() => expect(setGroupReadinessMock).toHaveBeenCalledWith('sess-1', 'alley', 'ready'))
    expect(await screen.findAllByText('Refreshed Group')).not.toHaveLength(0)
    expect(screen.queryByText('Stale Mutation Group')).not.toBeInTheDocument()
    expect(roomsGetMock).toHaveBeenCalledTimes(2)

    cleanup()
  })

  it('triggers AI takeover for an offline multiplayer speaker and refreshes room state', async () => {
    wsConnectedMock.mockReturnValue(true)
    aiTakeoverMock.mockResolvedValue({
      narrative: 'The ally checks the locked door.',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
      logs: [],
    })
    roomsGetMock
      .mockResolvedValueOnce({
        session_id: 'sess-1',
        is_multiplayer: true,
        room_code: '234567',
        current_speaker_user_id: 'u2',
        active_group_id: 'main',
        members: [
          { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true, seconds_since_seen: 0 },
          { user_id: 'u2', display_name: 'Ally', character_id: 'char-2', is_online: false, seconds_since_seen: 42 },
        ],
        party_groups: [{ id: 'main', name: 'Main', location: 'Hall', member_user_ids: ['me', 'u2'] }],
        pending_actions_by_group: { main: [] },
        group_readiness: { main: {} },
      })
      .mockResolvedValueOnce({
        session_id: 'sess-1',
        is_multiplayer: true,
        room_code: '234567',
        current_speaker_user_id: 'me',
        active_group_id: 'main',
        members: [
          { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true, seconds_since_seen: 0 },
          { user_id: 'u2', display_name: 'Ally', character_id: 'char-2', is_online: false, seconds_since_seen: 43 },
        ],
        party_groups: [{ id: 'main', name: 'Main', location: 'Hall', member_user_ids: ['me', 'u2'] }],
        pending_actions_by_group: { main: [] },
        group_readiness: { main: {} },
      })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    const takeoverButton = await screen.findByRole('button', { name: /AI 代演/ })
    expect(takeoverButton).toBeEnabled()
    fireEvent.click(takeoverButton)

    await waitFor(() => {
      expect(aiTakeoverMock).toHaveBeenCalledWith('sess-1', { request_id: expect.any(String) })
    })
    await waitFor(() => {
      expect(roomsGetMock).toHaveBeenCalledTimes(2)
    })
    expect(getSessionMock).toHaveBeenCalledTimes(2)

    cleanup()
  })

  it('blocks AI takeover while local multiplayer sync is disconnected', async () => {
    wsConnectedMock.mockReturnValue(false)
    aiTakeoverMock.mockResolvedValue({
      narrative: '这段不应该出现。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      is_multiplayer: true,
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
      logs: [],
    })
    roomsGetMock.mockResolvedValue({
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'u2',
      active_group_id: 'main',
      members: [
        { user_id: 'me', display_name: 'Me', character_id: 'char-1', is_online: true, seconds_since_seen: 0 },
        { user_id: 'u2', display_name: 'Ally', character_id: 'char-2', is_online: false, seconds_since_seen: 42 },
      ],
      party_groups: [{ id: 'main', name: 'Main', location: 'Hall', member_user_ids: ['me', 'u2'] }],
      pending_actions_by_group: { main: [] },
      group_readiness: { main: {} },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    const takeoverButton = await screen.findByRole('button', { name: /AI 代演/ })
    expect(takeoverButton).toBeDisabled()
    expect(takeoverButton).toHaveAttribute('title', '房间正在重新同步，请恢复连接后再使用 AI 代演')
    fireEvent.click(takeoverButton)

    expect(aiTakeoverMock).not.toHaveBeenCalled()

    cleanup()
  })

  it('多人同步断开时地图可读但禁止切换遭遇模板', async () => {
    wsConnectedMock.mockReturnValue(false)
    roomsGetMock.mockResolvedValue({
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'main',
      members: [
        { user_id: 'me', display_name: '我', character_id: 'char-1', is_online: true },
      ],
      party_groups: [{ id: 'main', name: '主队', location: '训练场', member_user_ids: ['me'] }],
      pending_actions_by_group: { main: [] },
      group_readiness: { main: {} },
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      is_multiplayer: true,
      game_state: {
        location_graph: {
          current_location_id: 'yard',
          nodes: [
            { id: 'yard', name: 'Training Yard', visited: true, encounter_template_ids: ['enc-yard'] },
            { id: 'well', name: '古井', discovered: true },
          ],
          edges: [{ from: 'yard', to: 'well' }],
          encounter_templates: [{
            id: 'enc-yard',
            location_id: 'yard',
            status: 'available',
            public: true,
            name: 'Construct Patrol',
            difficulty_hint: 'moderate',
            enemy_names: ['Clockwork Construct'],
          }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    const exit = await screen.findByRole('button', { name: '前往「古井」' })
    expect(exit).toBeDisabled()
    expect(exit.title).toMatch(/同步/)
    fireEvent.click(await screen.findByRole('button', { name: '地城图 · 查看已知地点和遭遇' }))

    expect(await screen.findByRole('heading', { name: '羊皮卷地城图' })).toBeInTheDocument()
    expect(screen.getAllByText('Construct Patrol').length).toBeGreaterThan(0)
    const encounters = screen.getByLabelText('此地已知遭遇')
    expect(within(encounters).getByText('同步暂停')).toBeInTheDocument()
    expect(within(encounters).getAllByText('房间正在重新同步，请恢复连接后再选择遭遇。').length).toBeGreaterThanOrEqual(2)

    const selectButton = screen.getByRole('button', { name: '选为下场遭遇' })
    expect(selectButton).toBeDisabled()
    expect(selectButton).toHaveAttribute('title', '房间正在重新同步，请恢复连接后再选择遭遇。')
    fireEvent.click(selectButton)

    expect(selectEncounterTemplateMock).not.toHaveBeenCalled()

    cleanup()
  })

  it('多人同步断开时禁用发言入口并阻止行动提交', async () => {
    wsConnectedMock.mockReturnValue(false)
    actionMock.mockResolvedValue({
      type: 'exploration',
      narrative: '这段不应该出现。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    roomsGetMock.mockResolvedValue({
      session_id: 'sess-1',
      is_multiplayer: true,
      room_code: '234567',
      current_speaker_user_id: 'me',
      active_group_id: 'main',
      members: [
        { user_id: 'me', display_name: '我', character_id: 'char-1', is_online: true },
      ],
      party_groups: [{ id: 'main', name: '主队', location: '大厅', member_user_ids: ['me'] }],
      pending_actions_by_group: { main: [] },
      group_readiness: { main: {} },
    })
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      is_multiplayer: true,
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [{ text: '推开大厅门', tags: [] }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>
    )

    const input = await screen.findByLabelText('✎ 自由行动')
    expect(input).not.toBeDisabled()
    expect(input).toHaveAttribute('placeholder', '房间正在重新同步，请恢复连接后再发言。')
    fireEvent.change(input, { target: { value: '连接恢复后检查门锁' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    const choice = screen.getByRole('button', { name: /推开大厅门/ })
    expect(choice).toBeDisabled()
    fireEvent.click(choice)

    expect(screen.getByRole('button', { name: /发送/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /跳过本轮/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Save checkpoint' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Open rest menu' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Prepare spells' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Open journal' }))
    expect(await screen.findByText('冒险卷宗')).toBeInTheDocument()
    expect(generateJournalMock).not.toHaveBeenCalled()
    expect(actionMock).not.toHaveBeenCalled()
    expect(wsSendMock).not.toHaveBeenCalled()

    cleanup()
  })

  it('blocks multiplayer actions while the authoritative room snapshot is still loading', async () => {
    const roomResponse = deferred()
    wsConnectedMock.mockReturnValue(true)
    roomsGetMock.mockReturnValue(roomResponse.promise)
    getSessionMock.mockResolvedValue({
      ...sessionFixture,
      session_revision: 4,
      is_multiplayer: true,
      game_state: {
        last_turn: {
          last_actor_user_id: null,
          player_choices: [{ text: 'Open the sealed door', tags: [] }],
        },
      },
      player: {
        id: 'char-1',
        name: 'Tester',
        char_class: 'Wizard',
        hp_current: 10,
        derived: { hp_max: 10, proficiency_bonus: 2, ability_modifiers: { int: 3 } },
        proficient_skills: [],
      },
    })

    render(
      <MemoryRouter initialEntries={['/adventure/sess-1']}>
        <Routes>
          <Route path="/adventure/:sessionId" element={<Adventure />} />
        </Routes>
      </MemoryRouter>,
    )

    expect(await screen.findByRole('button', { name: /Open the sealed door/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /发送/ })).toBeDisabled()
    expect(actionMock).not.toHaveBeenCalled()

    await act(async () => {
      roomResponse.resolve({
        session_id: 'sess-1',
        session_revision: 4,
        is_multiplayer: true,
        room_code: '234567',
        current_speaker_user_id: 'me',
        members: [{ user_id: 'me', character_id: 'char-1', is_online: true }],
        party_groups: [],
      })
      await roomResponse.promise
    })
  })
})
