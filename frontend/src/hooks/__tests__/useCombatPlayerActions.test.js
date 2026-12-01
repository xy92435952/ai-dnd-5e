import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { combatActionMock, classFeatureMock, rollDice3DMock, useItemMock } = vi.hoisted(() => ({
  combatActionMock: vi.fn(),
  classFeatureMock: vi.fn(),
  rollDice3DMock: vi.fn(),
  useItemMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  charactersApi: {
    useItem: useItemMock,
  },
  gameApi: {
    combatAction: combatActionMock,
    classFeature: classFeatureMock,
  },
}))

vi.mock('../../utils/diceRoller', () => ({
  rollDice3D: rollDice3DMock,
}))

import { useCombatPlayerActions } from '../useCombatPlayerActions'

describe('useCombatPlayerActions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    combatActionMock.mockResolvedValue({
      narration: '你采取了闪避姿态',
      turn_state: { action_used: true, dodging: true },
    })
    classFeatureMock.mockResolvedValue({
      narration: '你恢复了体力',
      turn_state: { bonus_action_used: true },
      class_resources: { second_wind_used: true },
      dice_roll: { faces: 10, result: 8, label: 'Second Wind 1d10+1' },
      hp_current: 9,
    })
    useItemMock.mockResolvedValue({
      item: 'Healing Potion',
      effect: 'heal',
      heal_amount: 6,
      hp_after: 10,
      equipment: { gear: [] },
      turn_state: { action_used: true },
    })
    rollDice3DMock.mockResolvedValue({ total: 6, rolls: [6] })
  })

  function renderActions(overrides = {}) {
    const processingRef = { current: false }
    const deps = {
      sessionId: 'sess-1',
      playerId: 'char-1',
      combat: {
        round_number: 1,
        current_turn_index: 0,
        turn_order: [{ character_id: 'char-1', id: 'char-1' }],
      },
      isProcessing: false,
      isPlayerTurn: vi.fn(() => true),
      processingRef,
      setIsProcessing: vi.fn(),
      setError: vi.fn(),
      setTurnState: vi.fn(),
      setClassResources: vi.fn(),
      setCombat: vi.fn(),
      session: {
        session_id: 'sess-1',
        player: {
          id: 'char-1',
          name: 'Tester',
          hp_current: 4,
          equipment: {
            gear: [
              { name: 'Healing Potion', zh: '治疗药水', consumable: true },
            ],
          },
        },
      },
      setSession: vi.fn(),
      showDice: vi.fn(),
      addLog: vi.fn(),
      ...overrides,
    }
    return { deps, processingRef, ...renderHook(() => useCombatPlayerActions(deps)) }
  }

  it.each([
    ['wild_shape', { form_name: 'Wolf' }],
    ['arcane_charge', { destination: '5_6' }],
    ['weapon_recall', { weapon_id: 'weapon-1' }],
  ])('replays the same %s parameters after a lost response and remount', async (feature, params) => {
    classFeatureMock.mockRejectedValueOnce(new Error('network'))
    const first = renderActions()
    await act(() => first.result.current.handleClassFeature(feature, params))
    const original = classFeatureMock.mock.calls[0]
    first.unmount()
    const next = renderActions()
    await act(() => next.result.current.handleClassFeature(feature, params))
    expect(classFeatureMock.mock.calls[1]).toEqual(original)
    expect(sessionStorage.getItem('combat-feature:sess-1:char-1')).toBeNull()
  })

  it('runs dodge through the existing combat action endpoint', async () => {
    const { result, deps, processingRef } = renderActions()

    await act(async () => {
      await result.current.handleDodge()
    })

    expect(combatActionMock).toHaveBeenCalledWith('sess-1', '闪避', null, false, false, '1:0:char-1', deps.combat.id || deps.combat.combat_id)
    expect(deps.setTurnState).toHaveBeenCalledWith({ action_used: true, dodging: true })
    expect(deps.addLog).toHaveBeenCalledWith({
      role: 'player',
      content: '你采取了闪避姿态',
      log_type: 'combat',
      state_changes: ['动作已用'],
    })
    expect(processingRef.current).toBe(false)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it.each([false, true])('reads a lost Rage result without sending again when recovery fails: %s', async (offline) => {
    classFeatureMock.mockRejectedValueOnce({ response: { status: 503 } })
    const loadCombatSnapshot = vi.fn()
    if (offline) loadCombatSnapshot.mockRejectedValueOnce(new Error('offline'))
    else loadCombatSnapshot.mockResolvedValueOnce({ pending_save: true })
    const { result, deps, processingRef } = renderActions({ loadCombatSnapshot })
    await act(() => result.current.handleClassFeature('rage'))
    expect(classFeatureMock).toHaveBeenCalledTimes(1)
    expect(loadCombatSnapshot).toHaveBeenCalledExactlyOnceWith({ throwOnError: true, scheduleAi: false })
    expect(JSON.parse(sessionStorage.getItem('combat-feature:sess-1:char-1')).payload.request_id)
      .toBe(classFeatureMock.mock.calls[0][2].request_id)
    expect(deps.setError).toHaveBeenLastCalledWith(expect.stringContaining(offline ? '网络恢复后' : '待选结果'))
    expect(processingRef.current).toBe(false)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
    expect(deps.showDice).not.toHaveBeenCalled()
  })

  it.each([false, true])('retains a committed Arcane Charge save prompt when snapshot failure is %s', async (snapshotFails) => {
    const prompt = { character_id: 'char-1', pending_reaction_id: 'landing-save', trigger: 'failed_saving_throw' }
    const turnState = { arcane_charge_used: true, pending_indomitable: prompt, movement_used: 3 }
    classFeatureMock.mockResolvedValueOnce({
      narration: '已到达落点，等待环境豁免选择。', pending_save: true, reaction_prompt: prompt,
      hp_current: 4, turn_state: turnState, class_resources: { indomitable_remaining: 2 },
      actor_state: { target_id: 'char-1', hp_current: 4, position: { x: 5, y: 6 } },
    })
    const loadCombatSnapshot = vi.fn()
    if (snapshotFails) loadCombatSnapshot.mockRejectedValueOnce(new Error('network'))
    else loadCombatSnapshot.mockResolvedValueOnce({})
    const { result, deps, processingRef } = renderActions({ loadCombatSnapshot })
    await act(() => result.current.handleClassFeature('arcane_charge', { destination: '5_6' }))
    expect(deps.setTurnState).toHaveBeenCalledWith(turnState)
    expect(deps.setClassResources).toHaveBeenCalledWith({ indomitable_remaining: 2 })
    expect(loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(sessionStorage.getItem('combat-feature:sess-1:char-1')).toBeNull()
    expect(classFeatureMock).toHaveBeenCalledTimes(1)
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(processingRef.current).toBe(false)
  })

  it('shows the actual server feature result and applies player hp', async () => {
    const { result, deps } = renderActions()

    await act(async () => {
      await result.current.handleClassFeature('second_wind')
    })

    expect(rollDice3DMock).not.toHaveBeenCalled()
    expect(deps.showDice).toHaveBeenCalledWith({
      source: 'server',
      faces: 10,
      result: 8,
      label: 'Second Wind 1d10+1',
      count: 1,
    })
    expect(classFeatureMock).toHaveBeenCalledWith('sess-1', 'second_wind', expect.objectContaining({entity_id:'char-1',request_id:expect.any(String)}))
    expect(deps.setClassResources).toHaveBeenCalledWith({ second_wind_used: true })

    const hpUpdater = deps.setCombat.mock.calls[0][0]
    expect(hpUpdater({
      entities: {
        'char-1': { id: 'char-1', hp_current: 4 },
      },
    }).entities['char-1'].hp_current).toBe(9)
  })

  it.each(['shadow_step', 'ki_flurry'])('does not invent a displayed roll for %s', async (feature) => {
    classFeatureMock.mockResolvedValueOnce({
      narration: 'Feature applied.',
      dice_roll: { faces: 20, result: 20, label: 'Legacy feature metadata' },
    })
    const { result, deps } = renderActions()
    await act(async () => { await result.current.handleClassFeature(feature) })
    expect(rollDice3DMock).not.toHaveBeenCalled()
    expect(deps.showDice).not.toHaveBeenCalled()
  })

  it('does not display a feature result before a failed server response', async () => {
    classFeatureMock.mockRejectedValueOnce(new Error('Network unavailable'))
    const { result, deps } = renderActions()
    await act(async () => { await result.current.handleClassFeature('second_wind') })
    expect(rollDice3DMock).not.toHaveBeenCalled()
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(deps.setClassResources).not.toHaveBeenCalled()
  })

  it('passes class feature params through to the API', async () => {
    classFeatureMock.mockResolvedValueOnce({
      narration: 'Lyra inspires Mara.',
      turn_state: { bonus_action_used: true },
      class_resources: { bardic_inspiration_remaining: 1 },
      actor_state: {
        target_id: 'char-1',
        class_resources: { bardic_inspiration_remaining: 1 },
      },
      target_state: {
        target_id: 'ally-1',
        class_resources: { bardic_inspiration: { die: 'd8', uses_remaining: 1 } },
      },
    })
    const { result, deps } = renderActions()

    await act(async () => {
      await result.current.handleClassFeature('bardic_inspiration', { target_id: 'ally-1' })
    })

    expect(rollDice3DMock).not.toHaveBeenCalled()
    expect(classFeatureMock).toHaveBeenCalledWith('sess-1', 'bardic_inspiration', expect.objectContaining({ target_id: 'ally-1', entity_id:'char-1', request_id:expect.any(String) }))
    expect(deps.setClassResources).toHaveBeenCalledWith({ bardic_inspiration_remaining: 1 })
    const combatUpdater = deps.setCombat.mock.calls[0][0]
    const updated = combatUpdater({
      entities: {
        'char-1': { id: 'char-1', class_resources: {} },
        'ally-1': { id: 'ally-1', class_resources: {} },
      },
    })
    expect(updated.entities['ally-1'].class_resources.bardic_inspiration.die).toBe('d8')
  })

  it('does not run class features when the current user does not control this turn', async () => {
    const { result, deps } = renderActions({ canActThisTurn: false })

    await act(async () => {
      await result.current.handleClassFeature('second_wind')
    })

    expect(classFeatureMock).not.toHaveBeenCalled()
    expect(rollDice3DMock).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).not.toHaveBeenCalled()
  })

  it('uses healing potions through the inventory endpoint and merges session state', async () => {
    const { result, deps, processingRef } = renderActions()

    await act(async () => {
      await result.current.handleHealingPotion()
    })

    expect(useItemMock).toHaveBeenCalledWith('char-1', 'Healing Potion', {
      session_id: 'sess-1',
      use_in_combat: true,
      combat_id: undefined,
      expected_turn_token: '1:0:char-1',
    })
    expect(deps.setTurnState).toHaveBeenCalledWith({ action_used: true })
    expect(deps.addLog).toHaveBeenCalledWith({
      role: 'player',
      content: '治疗药水 恢复 6 HP',
      log_type: 'combat',
      state_changes: ['Tester HP 4 -> 10', '动作已用'],
    })
    expect(deps.setSession).toHaveBeenCalledWith(expect.objectContaining({
      player: expect.objectContaining({
        hp_current: 10,
        equipment: { gear: [] },
      }),
    }))
    expect(processingRef.current).toBe(false)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('uses the controlled actor and only reloads the current combat state after a receipt', async () => {
    const loadCombatSnapshot = vi.fn().mockResolvedValue({ combat: {} })
    const { result, deps } = renderActions({ playerId: 'ally', loadCombatSnapshot,
      session: { player: { id: 'char-1', equipment: { gear: [] } }, companions: [
        { id: 'ally', name: 'Ally', equipment: { gear: [{ name: 'Healing Potion' }] } },
      ] },
    })
    await act(async () => { await result.current.handleHealingPotion() })
    expect(useItemMock).toHaveBeenCalledWith('ally', 'Healing Potion', expect.any(Object))
    expect(loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
    expect(deps.setSession).not.toHaveBeenCalled()
    expect(deps.setTurnState).not.toHaveBeenCalled()
  })

  it('shows a local error when no healing potion is available', async () => {
    const { result, deps } = renderActions({
      session: {
        session_id: 'sess-1',
        player: {
          id: 'char-1',
          equipment: { gear: [{ name: 'Rope' }] },
        },
      },
    })

    await act(async () => {
      await result.current.handleHealingPotion()
    })

    expect(deps.setError).toHaveBeenCalledWith('背包中没有可用的治疗药剂')
    expect(useItemMock).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).not.toHaveBeenCalled()
  })
})
