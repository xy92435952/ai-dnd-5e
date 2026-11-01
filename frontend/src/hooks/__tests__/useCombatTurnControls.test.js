import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { delayTurnMock, endTurnMock, getCombatMock, rollDice3DMock } = vi.hoisted(() => ({
  delayTurnMock: vi.fn(),
  endTurnMock: vi.fn(),
  getCombatMock: vi.fn(),
  rollDice3DMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    delayTurn: delayTurnMock,
    endTurn: endTurnMock,
    getCombat: getCombatMock,
  },
}))

vi.mock('../../utils/diceRoller', () => ({
  rollDice3D: rollDice3DMock,
}))

import { useCombatTurnControls } from '../useCombatTurnControls'

describe('useCombatTurnControls', () => {
  it('appends the saved end-save record from an end-turn response', async () => {
    sessionStorage.clear()
    const entry = { id: 'saved-end-save', role: 'system', content: '原服务器豁免结果', log_type: 'combat' }
    endTurnMock.mockResolvedValue({ end_save_logs: [entry] })
    getCombatMock.mockResolvedValue({ current_turn_index: 0, turn_order: [{ is_player: true }] })
    const { result, deps } = renderControls()
    await act(async () => result.current.handleEndTurn())
    expect(deps.addLog).toHaveBeenCalledWith(entry)
    sessionStorage.clear()
  })

  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    rollDice3DMock.mockResolvedValue({ total: 4, rolls: [4] })
  })

  function renderControls(overrides = {}) {
    const processingRef = { current: false }
    const aiTimer = { current: null }
    const deps = {
      sessionId: 'sess-1',
      combat: { current_turn_index: 0, turn_order: [{ is_player: true, character_id: 'char-1' }] },
      isProcessing: false,
      isPlayerTurn: vi.fn(() => true),
      processingRef,
      aiTimer,
      setIsProcessing: vi.fn(),
      setMoveMode: vi.fn(),
      setHelpMode: vi.fn(),
      setError: vi.fn(),
      setCombat: vi.fn(),
      setTurnState: vi.fn(),
      setCombatOver: vi.fn(),
      addLog: vi.fn(),
      triggerAiTurn: vi.fn(),
      loadCombat: vi.fn(async () => ({ combat: await getCombatMock('sess-1') })),
      isSyncBlocked: vi.fn(() => false),
      ...overrides,
    }
    deps.combat = { combat_id: 'battle-1', ...deps.combat }
    return { deps, processingRef, aiTimer, ...renderHook(() => useCombatTurnControls(deps)) }
  }

  it('ends the turn, loads fresh combat, and schedules ai when the next turn is not a player', async () => {
    endTurnMock.mockResolvedValue({
      next_turn_index: 1,
      round_number: 2,
      expired_conditions: ['迟缓结束'],
    })
    getCombatMock.mockResolvedValue({
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })

    const { result, deps, aiTimer } = renderControls()

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(endTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1', expect.objectContaining({ combatId: 'battle-1', requestId: expect.any(String) }))
    expect(deps.addLog).toHaveBeenCalledWith({
      role: 'system',
      content: '迟缓结束',
      log_type: 'system',
    })
    expect(deps.setMoveMode).toHaveBeenCalledWith(false)
    expect(deps.setHelpMode).toHaveBeenCalledWith(false)
    expect(getCombatMock).toHaveBeenCalledWith('sess-1')
    expect(deps.loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(aiTimer.current).not.toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })
    expect(deps.triggerAiTurn).toHaveBeenCalled()
  })

  it('rechecks realtime synchronization before the queued next-turn AI callback', async () => {
    let syncBlocked = false
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 2 })
    getCombatMock.mockResolvedValue({
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })
    const { result, deps } = renderControls({
      isSyncBlocked: vi.fn(() => syncBlocked),
    })

    await act(async () => {
      await result.current.handleEndTurn()
    })
    syncBlocked = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('rechecks current driver authority before the queued next-turn AI callback', async () => {
    let hasAuthority = true
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 2 })
    getCombatMock.mockResolvedValue({
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })
    const { result, deps } = renderControls({
      canDriveAiTurnsNow: vi.fn(() => hasAuthority),
    })

    await act(async () => {
      await result.current.handleEndTurn()
    })
    hasAuthority = false
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('submits Bardic Inspiration for an end-of-turn condition save', async () => {
    endTurnMock.mockResolvedValue({
      next_turn_index: 1,
      round_number: 1,
      condition_end_saves: [{
        save: {
          bardic_inspiration: {
            spent: true,
            die: 'd8',
            roll: 4,
            uses_remaining: 0,
          },
        },
      }],
    })
    getCombatMock.mockResolvedValue({
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })
    const setClassResources = vi.fn()
    const setUseBardicEndSave = vi.fn()
    const showDice = vi.fn()

    const { result } = renderControls({
      classResources: { bardic_inspiration: { die: 'd8', uses_remaining: 1 } },
      useBardicEndSave: true,
      setUseBardicEndSave,
      setClassResources,
      showDice,
    })

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(rollDice3DMock).not.toHaveBeenCalled()
    expect(showDice).toHaveBeenCalledWith({
      source: 'server',
      faces: 8,
      result: 4,
      label: 'Bardic Inspiration d8',
      count: 1,
    })
    expect(endTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1', {
      combatId: 'battle-1', requestId: expect.any(String), useBardicInspiration: true,
    })
    expect(setUseBardicEndSave).toHaveBeenCalledWith(false)
    expect(setClassResources).not.toHaveBeenCalled() // Resources come from the fresh snapshot.

  })

  it('sets player turn state when the fresh next turn is a player', async () => {
    endTurnMock.mockResolvedValue({ next_turn_index: 0, round_number: 1 })
    getCombatMock.mockResolvedValue({
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }],
      turn_states: {
        'char-1': { action_used: false },
      },
    })

    const { result, deps } = renderControls()

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(deps.setTurnState).toHaveBeenCalledWith({ action_used: false })
  })

  it('delays the current player turn to the round end and logs the placement', async () => {
    delayTurnMock.mockResolvedValue({
      next_turn_index: 0,
      round_number: 1,
      turn_order_delayed: true,
      delayed_turn: {
        actor_id: 'char-1',
        actor_name: 'Delay Hero',
        from_index: 0,
        to_index: 2,
        moved: true,
      },
    })
    getCombatMock.mockResolvedValue({
      current_turn_index: 0,
      turn_order: [
        { character_id: 'enemy-1', is_player: false },
        { character_id: 'ally-1', is_player: true },
        { character_id: 'char-1', is_player: true },
      ],
    })

    const { result, deps } = renderControls()

    await act(async () => {
      await result.current.handleDelayTurn()
    })

    expect(delayTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1', null, expect.objectContaining({ combatId: 'battle-1', requestId: expect.any(String) }))
    expect(endTurnMock).not.toHaveBeenCalled()
    expect(deps.addLog).toHaveBeenCalledWith({
      role: 'system',
      content: 'Delay Hero 延迟行动，将回合移到本轮末尾。',
      log_type: 'combat',
      dice_result: expect.objectContaining({
        type: 'delay_turn',
        actor_id: 'char-1',
        moved: true,
      }),
    })
    expect(getCombatMock).toHaveBeenCalledWith('sess-1')
  })

  it('delays the current player turn after the selected later combatant', async () => {
    delayTurnMock.mockResolvedValue({
      next_turn_index: 0,
      round_number: 1,
      turn_order_delayed: true,
      delayed_turn: {
        actor_id: 'char-1',
        actor_name: 'Delay Hero',
        after_entity_id: 'enemy-1',
        after_entity_name: 'Goblin Guard',
        placement: 'after_target',
        from_index: 0,
        to_index: 1,
        moved: true,
      },
    })
    getCombatMock.mockResolvedValue({
      current_turn_index: 0,
      turn_order: [
        { character_id: 'enemy-1', is_player: false },
        { character_id: 'char-1', is_player: true },
      ],
    })

    const { result, deps } = renderControls()

    await act(async () => {
      await result.current.handleDelayTurn('enemy-1')
    })

    expect(delayTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1', 'enemy-1', expect.objectContaining({ combatId: 'battle-1', requestId: expect.any(String) }))
    expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      content: 'Delay Hero 延迟行动，将回合移到 Goblin Guard 之后。',
      dice_result: expect.objectContaining({
        type: 'delay_turn',
        after_entity_id: 'enemy-1',
      }),
    }))
  })

  it('does not delay after the current actor spent turn resources', async () => {
    const { result, deps } = renderControls({
      combat: {
        current_turn_index: 0,
        turn_order: [{ character_id: 'char-1', is_player: true }],
        turn_states: {
          'char-1': {
            action_used: true,
            bonus_action_used: false,
            movement_used: 0,
            attacks_made: 1,
          },
        },
      },
    })

    await act(async () => {
      await result.current.handleDelayTurn()
    })

    expect(delayTurnMock).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).not.toHaveBeenCalled()
  })

  it('lets the ai combat driver delay an AI-controlled turn', async () => {
    delayTurnMock.mockResolvedValue({
      next_turn_index: 0,
      round_number: 1,
      turn_order_delayed: true,
      delayed_turn: {
        actor_id: 'enemy-1',
        actor_name: 'Delay Enemy',
        from_index: 0,
        to_index: 1,
        moved: true,
      },
    })
    getCombatMock.mockResolvedValue({
      current_turn_index: 0,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })

    const { result, deps } = renderControls({
      canActThisTurn: false,
      canDriveAiTurns: true,
      isPlayerTurn: vi.fn(() => false),
      combat: {
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      },
    })

    await act(async () => {
      await result.current.handleDelayTurn()
    })

    expect(delayTurnMock).toHaveBeenCalledWith('sess-1', '1:0:enemy-1', null, expect.objectContaining({ combatId: 'battle-1', requestId: expect.any(String) }))
    expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      content: 'Delay Enemy 延迟行动，将回合移到本轮末尾。',
      dice_result: expect.objectContaining({
        type: 'delay_turn',
        actor_id: 'enemy-1',
      }),
    }))
  })

  it('does not let a non-driver delay an AI-controlled turn', async () => {
    const { result, deps } = renderControls({
      canActThisTurn: false,
      canDriveAiTurns: false,
      isPlayerTurn: vi.fn(() => false),
      combat: {
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      },
    })

    await act(async () => {
      await result.current.handleDelayTurn()
    })

    expect(delayTurnMock).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).not.toHaveBeenCalled()
  })

  it('stores lair action prompts from end turn without auto-driving the next ai turn', async () => {
    const setLairActionPrompt = vi.fn()
    const setLegendaryActionPrompt = vi.fn()
    const lairPrompt = {
      source_id: 'lair-1',
      source_name: 'Cracked Shrine',
      actions: [{ id: 'pulse', name: 'Seismic Pulse' }],
    }
    endTurnMock.mockResolvedValue({
      next_turn_index: 1,
      round_number: 2,
      lair_action_prompt: lairPrompt,
    })
    getCombatMock.mockResolvedValue({
      lair_action_prompt: lairPrompt,
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })

    const { result, deps, aiTimer } = renderControls({ setLairActionPrompt, setLegendaryActionPrompt })

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(setLegendaryActionPrompt).toHaveBeenCalledWith(null)
    expect(setLairActionPrompt).toHaveBeenCalledWith(lairPrompt)
    expect(aiTimer.current).toBeNull()
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('stores legendary action prompts from end turn without auto-driving the next ai turn', async () => {
    const setLegendaryActionPrompt = vi.fn()
    const legendaryPrompt = {
      actor_id: 'dragon-1',
      actor_name: 'Dragon',
      actions: [{ id: 'tail', name: 'Tail Strike' }],
    }
    endTurnMock.mockResolvedValue({
      next_turn_index: 1,
      round_number: 1,
      legendary_action_prompt: legendaryPrompt,
    })
    getCombatMock.mockResolvedValue({
      legendary_action_prompt: legendaryPrompt,
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })

    const { result, deps, aiTimer } = renderControls({ setLegendaryActionPrompt })

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(setLegendaryActionPrompt).toHaveBeenCalledWith(legendaryPrompt)
    expect(aiTimer.current).toBeNull()
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('logs start-of-turn hazard damage returned by end turn', async () => {
    endTurnMock.mockResolvedValue({
      next_turn_index: 1,
      round_number: 1,
      turn_start_hazard_log: 'Goblin triggers sparking conduit, taking 3 lightning damage. HP 7->4',
      turn_start_hazard: {
        trigger: 'turn_start',
        target_id: 'enemy-1',
        final_damage: 3,
      },
    })
    getCombatMock.mockResolvedValue({
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })

    const { result, deps } = renderControls()

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(deps.addLog).toHaveBeenCalledWith({
      role: 'system',
      content: 'Goblin triggers sparking conduit, taking 3 lightning damage. HP 7->4',
      log_type: 'combat',
      dice_result: {
        damage: 3,
        hazard: {
          trigger: 'turn_start',
          target_id: 'enemy-1',
          final_damage: 3,
        },
      },
    })
  })

  it('does not end turn when a multiplayer observer is watching another player turn', async () => {
    const { result, deps } = renderControls({ canActThisTurn: false })

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(endTurnMock).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).not.toHaveBeenCalled()
  })

  it('does not end turn when the current combat entry is AI-controlled', async () => {
    const isPlayerTurn = vi.fn(() => false)
    const { result, deps } = renderControls({
      isPlayerTurn,
      combat: {
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      },
    })

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(isPlayerTurn).toHaveBeenCalled()
    expect(endTurnMock).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).not.toHaveBeenCalled()
  })

  it('does not auto-drive ai after ending turn on non-driver clients', async () => {
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 2 })
    getCombatMock.mockResolvedValue({
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    })

    const { result, deps, aiTimer } = renderControls({ canDriveAiTurns: false })

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(endTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1', expect.objectContaining({ combatId: 'battle-1', requestId: expect.any(String) }))
    expect(aiTimer.current).toBeNull()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('refreshes combat and clears a rejected stale command', async () => {
    const freshCombat = {
      current_turn_index: 1,
      turn_order: [
        { character_id: 'char-1', is_player: true },
        { character_id: 'enemy-1', is_player: false },
      ],
    }
    endTurnMock.mockRejectedValue(Object.assign(new Error('End turn token is stale; refresh combat state'), { status: 409 }))
    getCombatMock.mockResolvedValue(freshCombat)

    const { result, deps, processingRef } = renderControls()

    await act(async () => {
      await result.current.handleEndTurn()
    })

    expect(endTurnMock).toHaveBeenCalledWith('sess-1', '1:0:char-1', expect.objectContaining({ combatId: 'battle-1', requestId: expect.any(String) }))
    expect(getCombatMock).toHaveBeenCalledWith('sess-1')
    expect(deps.loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(deps.setCombat).not.toHaveBeenCalledWith(freshCombat)
    expect(deps.setError).toHaveBeenCalledWith('')
    expect(deps.setError).toHaveBeenCalledWith('战斗状态已经更新，请稍等刷新后再操作。')
    expect(result.current.turnNeedsRecovery).toBe(false)
    expect(processingRef.current).toBe(false)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })
  it('replays the original choice after remount even when the turn and Bardic selection changed', async () => {
    endTurnMock.mockRejectedValueOnce(new Error('network lost'))
    const first = renderControls({
      classResources: { bardic_inspiration: { die: 'd8', uses_remaining: 1 } },
      useBardicEndSave: true,
    })
    await act(async () => { await first.result.current.handleEndTurn() })
    expect(first.result.current.turnNeedsRecovery).toBe(true)
    const original = endTurnMock.mock.calls[0]
    first.unmount()
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 1 })
    const fresh = { current_turn_index: 0, round_number: 3,
      turn_order: [{ character_id: 'char-1', is_player: true }],
      turn_states: { 'char-1': { action_used: false } } }
    getCombatMock.mockResolvedValue(fresh)
    const resumed = renderControls({ canActThisTurn: false, useBardicEndSave: false,
      combat: { combat_id: 'battle-1', current_turn_index: 1,
        turn_order: [{ character_id: 'char-1' }, { character_id: 'enemy-1' }] } })
    expect(resumed.result.current.turnNeedsRecovery).toBe(true)
    await act(async () => { await resumed.result.current.handleRecoverTurn() })
    expect(endTurnMock.mock.calls[1]).toEqual(original)
    expect(resumed.deps.setCombat).not.toHaveBeenCalled()
    expect(resumed.deps.setTurnState).toHaveBeenCalledWith({ action_used: false })
    expect(resumed.result.current.turnNeedsRecovery).toBe(false)
  })

  it('keeps a committed request pending until refresh succeeds without duplicating its log', async () => {
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 1,
      expired_conditions: ['Poison ended'], legendary_action_prompt: { window_id: 'old' } })
    const fresh = { current_turn_index: 0, turn_order: [{ character_id: 'enemy-1', is_player: false }],
      legendary_action_prompt: { window_id: 'new' } }
    const loadCombat = vi.fn().mockRejectedValueOnce(new Error('refresh lost'))
      .mockResolvedValueOnce({ combat: fresh })
    const setLegendaryActionPrompt = vi.fn()
    const view = renderControls({ loadCombat, setLegendaryActionPrompt })
    await act(async () => { await view.result.current.handleEndTurn() })
    expect(view.result.current.turnNeedsRecovery).toBe(true)
    await act(async () => { await view.result.current.handleDelayTurn('enemy-1') })
    expect(delayTurnMock).not.toHaveBeenCalled()
    expect(endTurnMock.mock.calls[1]).toEqual(endTurnMock.mock.calls[0])
    expect(view.deps.addLog).toHaveBeenCalledTimes(1)
    expect(setLegendaryActionPrompt).toHaveBeenCalledWith({ window_id: 'new' })
    expect(setLegendaryActionPrompt).not.toHaveBeenCalledWith({ window_id: 'old' })
    expect(view.aiTimer.current).toBeNull()
    expect(view.result.current.turnNeedsRecovery).toBe(false)
  })

  it('does not apply an old completion receipt over a new combat', async () => {
    endTurnMock.mockResolvedValue({ combat_over: true, outcome: 'victory' })
    getCombatMock.mockResolvedValue({ combat_id: 'new-battle', current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }], turn_states: {} })
    const view = renderControls()
    await act(async () => { await view.result.current.handleEndTurn() })
    expect(view.deps.loadCombat).toHaveBeenCalled()
    expect(view.deps.setCombatOver).not.toHaveBeenCalled()
    expect(view.deps.setCombat).not.toHaveBeenCalled()
  })

  it('loads a start-of-turn save choice without logging unresolved damage or advancing AI', async () => {
    endTurnMock.mockResolvedValue({ next_turn_index: 1, round_number: 1, pending_save: true,
      turn_start_hazard: { trigger: 'turn_start', pending_save: true, pending_reaction_id: 'hazard-1' } })
    const nextState = { pending_indomitable: { pending_reaction_id: 'hazard-1', trigger: 'failed_save' } }
    getCombatMock.mockResolvedValue({ current_turn_index: 1, reaction_pending: true,
      turn_order: [{ character_id: 'char-1', is_player: true }, { character_id: 'ward-1', is_player: true }],
      turn_states: { 'ward-1': nextState } })
    const view = renderControls()
    await act(async () => { await view.result.current.handleEndTurn() })
    expect(view.deps.setTurnState).toHaveBeenCalledWith(nextState)
    expect(view.deps.addLog).not.toHaveBeenCalled()
    expect(view.aiTimer.current).toBeNull()
    expect(view.deps.triggerAiTurn).not.toHaveBeenCalled()
    expect(view.result.current.turnNeedsRecovery).toBe(false)
  })

  it('blocks a second submission before React rerenders and keeps one request id', async () => {
    let resolveEnd
    endTurnMock.mockImplementationOnce(() => new Promise(resolve => { resolveEnd = resolve }))
    getCombatMock.mockResolvedValue({ current_turn_index: 0, turn_order: [{ character_id: 'char-1', is_player: true }] })
    const view = renderControls()
    await act(async () => {
      const pending = view.result.current.handleEndTurn()
      await view.result.current.handleEndTurn()
      expect(endTurnMock).toHaveBeenCalledTimes(1)
      resolveEnd({ next_turn_index: 1 })
      await pending
    })
    expect(view.result.current.turnNeedsRecovery).toBe(false)
  })

  it.each(['readied_attack', 'readied_spell', 'readied_move'])(
    'keeps AI paused for an arrival %s choice even when no saving throw is pending', async trigger => {
      endTurnMock.mockResolvedValue({ pending_save: false, awaiting_attack: true,
        reaction_prompt: { pending_reaction_id: 'arrival-ready', trigger },
        turn_start_hazard: { trigger: 'banishment_returns', pending_reaction_id: 'arrival-ready' } })
      getCombatMock.mockResolvedValue({ current_turn_index: 1, reaction_pending: true,
        turn_order: [{ character_id: 'char-1', is_player: true }, { character_id: 'enemy-1', is_player: false }],
        turn_states: { 'char-1': { pending_ready_trigger: {
          pending_reaction_id: 'arrival-ready', trigger, can_react: true,
        } } } })
      const view = renderControls()
      await act(async () => { await view.result.current.handleEndTurn() })
      expect(view.deps.loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
      expect(view.deps.addLog).not.toHaveBeenCalled()
      expect(view.aiTimer.current).toBeNull()
      expect(view.deps.triggerAiTurn).not.toHaveBeenCalled()
      expect(view.result.current.turnNeedsRecovery).toBe(false)
    })

})
