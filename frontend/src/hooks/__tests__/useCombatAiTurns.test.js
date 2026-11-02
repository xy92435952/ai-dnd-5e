import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { getCombatMock, aiTurnMock } = vi.hoisted(() => ({
  getCombatMock: vi.fn(),
  aiTurnMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    getCombat: getCombatMock,
    aiTurn: aiTurnMock,
  },
}))

import { useCombatAiTurns } from '../useCombatAiTurns'
import { aiTurnCommands } from '../../api/aiTurnCommands'

describe('useCombatAiTurns', () => {
  it.each([false, true])('waits for an AI return owned by the current or another player (%s)', async privatePrompt => {
    const prompt = { trigger: 'failed_saving_throw', reactor_character_id: 'char-1', pending_reaction_id: 'arrival' }
    const combat = { combat_id: 'battle-return', round_number: 2, current_turn_index: 0,
      turn_order: [{ character_id: 'ally', is_player: false }] }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat, reaction_pending: true })
    aiTurnMock.mockResolvedValue({ actor_id: 'ally', actor_name: '同行者', damage: 9,
      next_turn_index: 0, round_number: 2, ai_return: true, ai_turn_resumable: false,
      banishment_return: { pending_reaction_id: 'arrival' },
      reaction_prompt: privatePrompt ? null : prompt, player_can_react: !privatePrompt })
    const { result, deps } = renderAiTurns()
    await act(async () => {
      const task = result.current.triggerAiTurn()
      await vi.runAllTimersAsync()
      await task
    })
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
    expect(aiTurnMock).toHaveBeenCalledWith('sess-1', '2:0:ally', 'battle-return')
    if (!privatePrompt) expect(deps.setReactionPrompt).toHaveBeenLastCalledWith(prompt)
    expect(deps.setCombatOver).not.toHaveBeenCalled()
  })
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    sessionStorage.clear()
  })

  function renderAiTurns(overrides = {}) {
    const processingRef = { current: false }
    const deps = {
      sessionId: 'sess-1',
      userId: 'user-1',
      playerId: 'char-1',
      processingRef,
      setIsProcessing: vi.fn(),
      setCombat: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setCombatOver: vi.fn(),
      addLog: vi.fn(),
      showDice: vi.fn(),
      loadCombatSnapshot: vi.fn(async () => {
        const data = await getCombatMock()
        return { combat: data ? { combat_id: 'battle-1', ...data } : null }
      }),
      isSyncBlocked: vi.fn(() => false),
      canDriveAiTurnsNow: vi.fn(() => true),
      ...overrides,
    }
    return { deps, processingRef, ...renderHook(() => useCombatAiTurns(deps)) }
  }

  it('keeps the bonus-action detail in the AI driver log', async () => {
    getCombatMock.mockResolvedValueOnce({ round_number: 1, current_turn_index: 0,
      turn_order: [{ character_id: 'knight', is_player: false }], turn_states: {} })
    const bonus = { attack: { d20: 14, hit: true }, damage: 7 }
    aiTurnMock.mockResolvedValueOnce({ actor_id: 'knight', actor_name: '奥法骑士',
      narration: '战争魔法攻击', attack_result: bonus.attack, damage: 7,
      war_magic_attack: bonus, combat_over: true, outcome: 'victory' })
    const { result, deps } = renderAiTurns()
    await act(async () => { await result.current.triggerAiTurn() })
    expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      dice_result: expect.objectContaining({ war_magic_attack: bonus }),
    }))
  })

  it('does not fetch or submit AI turns while realtime synchronization is blocked', async () => {
    const { result, deps } = renderAiTurns({ isSyncBlocked: vi.fn(() => true) })

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.loadCombatSnapshot).not.toHaveBeenCalled()
    expect(getCombatMock).not.toHaveBeenCalled()
    expect(aiTurnMock).not.toHaveBeenCalled()
  })

  it('does not fetch or submit AI turns after losing the current driver authority', async () => {
    const { result, deps } = renderAiTurns({ canDriveAiTurnsNow: vi.fn(() => false) })

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.loadCombatSnapshot).not.toHaveBeenCalled()
    expect(aiTurnMock).not.toHaveBeenCalled()
  })

  it('waits for another player without needing their private prompt', async () => {
    getCombatMock.mockResolvedValue({ reaction_pending: true, current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }], turn_states: {} })
    const { result, deps } = renderAiTurns()
    await act(async () => { await result.current.triggerAiTurn() })
    expect(aiTurnMock).not.toHaveBeenCalled()
    expect(deps.addLog).not.toHaveBeenCalled()
  })

  it('applies an ai result, waits, then stops when the next fresh combat is a player turn', async () => {
    getCombatMock
      .mockResolvedValueOnce({
        combat_id: 'battle-1',
        round_number: 1,
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      })
      .mockResolvedValueOnce({
        current_turn_index: 1,
        turn_order: [
          { character_id: 'enemy-1', is_player: false },
          { character_id: 'char-1', is_player: true },
        ],
        turn_states: {
          'char-1': { action_used: false, movement_used: 0 },
        },
      })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: '哥布林',
      narration: '哥布林挥刀',
      attack_result: { d20: 12 },
      damage: 3,
      target_id: 'char-1',
      target_new_hp: 9,
      target_state: {
        target_id: 'char-1',
        new_hp: 0,
        death_saves: { successes: 0, failures: 1, stable: false },
        conditions: ['unconscious'],
        life_state: 'dying',
      },
      next_turn_index: 1,
      round_number: 1,
      entity_positions: { 'char-1': { x: 5, y: 5 } },
    })

    const { result, deps, processingRef } = renderAiTurns()

    await act(async () => {
      const promise = result.current.triggerAiTurn()
      await Promise.resolve()
      await Promise.resolve()
      await vi.runOnlyPendingTimersAsync()
      await promise
    })

    expect(aiTurnMock).toHaveBeenCalledWith('sess-1', '1:0:enemy-1', 'battle-1')
    expect(deps.addLog).toHaveBeenCalledWith({
      role: 'enemy',
      content: '哥布林挥刀',
      log_type: 'combat',
      dice_result: {
        attack: { d20: 12 },
        damage: 3,
      },
      state_changes: [
        'char-1 HP 0',
        '死亡豁免 成功 0/3，失败 1/3',
        '状态 unconscious',
      ],
    })
    expect(deps.setCombat).not.toHaveBeenCalled() // The fresh loader owns HP and positions.
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(processingRef.current).toBe(false)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('clears stale reaction prompts when the refreshed ai-loop snapshot has no pending reaction', async () => {
    getCombatMock.mockResolvedValueOnce({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }],
      turn_states: {
        'char-1': { reaction_used: true },
      },
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.setTurnState).toHaveBeenCalledWith({ reaction_used: true })
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
    expect(aiTurnMock).not.toHaveBeenCalled()
  })

  it('pauses the ai loop when a reaction prompt is returned', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: '哥布林',
      narration: '哥布林攻击',
      attack_result: {},
      target_id: 'char-1',
      target_new_hp: 10,
      next_turn_index: 0,
      round_number: 1,
      reaction_prompt: { context: '可用反应' },
      player_can_react: true,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.setReactionPrompt).toHaveBeenCalledWith({
      context: '可用反应',
      reactor_character_id: 'char-1',
    })
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('pauses the ai loop when a lair action prompt is returned', async () => {
    const setLairActionPrompt = vi.fn()
    const setLegendaryActionPrompt = vi.fn()
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Goblin Boss',
      narration: 'Goblin Boss advances.',
      attack_result: {},
      next_turn_index: 0,
      round_number: 2,
      lair_action_prompt: {
        source_id: 'lair-1',
        source_name: 'Cracked Shrine',
        actions: [{ id: 'pulse', name: 'Seismic Pulse' }],
      },
    })

    const { result, deps } = renderAiTurns({ setLairActionPrompt, setLegendaryActionPrompt })

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(setLairActionPrompt).toHaveBeenCalledWith({
      source_id: 'lair-1',
      source_name: 'Cracked Shrine',
      actions: [{ id: 'pulse', name: 'Seismic Pulse' }],
    })
    expect(setLegendaryActionPrompt).toHaveBeenCalledWith(null)
    expect(deps.setCombatOver).not.toHaveBeenCalled()
  })

  it('pauses the ai loop when a legendary action prompt is returned', async () => {
    const setLegendaryActionPrompt = vi.fn()
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Dragon',
      narration: 'Dragon ends its turn.',
      attack_result: {},
      next_turn_index: 0,
      round_number: 1,
      legendary_action_prompt: {
        actor_id: 'dragon-1',
        actor_name: 'Dragon',
        actions: [{ id: 'tail', name: 'Tail Strike' }],
      },
    })

    const { result } = renderAiTurns({ setLegendaryActionPrompt })

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(setLegendaryActionPrompt).toHaveBeenCalledWith({
      actor_id: 'dragon-1',
      actor_name: 'Dragon',
      actions: [{ id: 'tail', name: 'Tail Strike' }],
    })
  })

  it('adds skirmisher reposition summaries to ai combat logs', async () => {
    getCombatMock
      .mockResolvedValueOnce({
        round_number: 1,
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      })
      .mockResolvedValueOnce({
        current_turn_index: 1,
        turn_order: [
          { character_id: 'enemy-1', is_player: false },
          { character_id: 'char-1', is_player: true },
        ],
        turn_states: {
          'char-1': { action_used: false, movement_used: 0 },
        },
      })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Knife Dancer',
      narration: 'Knife Dancer throws a blade and slips back.',
      attack_result: {},
      target_id: 'char-1',
      next_turn_index: 1,
      round_number: 1,
      skirmisher_reposition: {
        from: { x: 5, y: 2 },
        to: { x: 5, y: 0 },
        steps: 2,
      },
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      const promise = result.current.triggerAiTurn()
      await Promise.resolve()
      await Promise.resolve()
      await vi.runOnlyPendingTimersAsync()
      await promise
    })

    expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({
      state_changes: ['游击撤步 10ft：5,2 -> 5,0'],
    }))
  })

  it('does not drive an ai turn when fresh combat already contains a pending player reaction', async () => {
    const pendingReaction = {
      trigger: 'incoming_attack',
      attacker_id: 'enemy-1',
      available_reactions: [{ type: 'shield' }],
    }
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      turn_states: {
        'char-1': { pending_attack_reaction: pendingReaction },
      },
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(aiTurnMock).not.toHaveBeenCalled()
    expect(deps.setTurnState).toHaveBeenCalledWith({ pending_attack_reaction: pendingReaction })
    expect(deps.setReactionPrompt).toHaveBeenCalledWith({
      ...pendingReaction,
      reactor_character_id: 'char-1',
      target_id: 'enemy-1',
    })
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('does not drive an ai turn when fresh combat carries an explicit player reaction prompt', async () => {
    const reactionPrompt = {
      trigger: 'spell_cast',
      reactor_character_id: 'char-1',
      options: [{ type: 'counterspell' }],
    }
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      turn_states: {
        'char-1': { reaction_used: false },
      },
      player_can_react: true,
      reaction_prompt: reactionPrompt,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(aiTurnMock).not.toHaveBeenCalled()
    expect(deps.setTurnState).toHaveBeenCalledWith({ reaction_used: false })
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(reactionPrompt)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('pauses ai and stores reaction prompts for another controlled character as a watcher notice', async () => {
    getCombatMock.mockResolvedValueOnce({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Enemy Mage',
      narration: 'Enemy Mage begins casting.',
      attack_result: {},
      target_id: 'guest-char',
      target_new_hp: null,
      next_turn_index: 0,
      round_number: 1,
      reaction_prompt: {
        trigger: 'spell_cast',
        reactor_character_id: 'guest-char',
      },
      player_can_react: true,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      const promise = result.current.triggerAiTurn()
      await Promise.resolve()
      await Promise.resolve()
      await vi.runOnlyPendingTimersAsync()
      await promise
    })

    expect(deps.setReactionPrompt).toHaveBeenCalledWith({
      trigger: 'spell_cast',
      reactor_character_id: 'guest-char',
    })
    expect(deps.setTurnState).not.toHaveBeenCalledWith({ action_used: false })
  })

  it('routes ai-turn reaction prompts through the shared resolver', async () => {
    getCombatMock.mockResolvedValueOnce({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      turn_states: {
        'char-1': { reaction_used: false },
      },
    })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Enemy Mage',
      narration: 'Enemy Mage begins casting.',
      attack_result: {},
      target_id: 'char-1',
      target_new_hp: 10,
      next_turn_index: 0,
      round_number: 1,
      player_can_react: true,
      reaction_prompt: {
        trigger: 'spell_cast',
        reactor_character_id: 'char-1',
        options: [{ type: 'counterspell' }],
      },
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      const promise = result.current.triggerAiTurn()
      await Promise.resolve()
      await Promise.resolve()
      await vi.runOnlyPendingTimersAsync()
      await promise
    })

    expect(deps.setReactionPrompt).toHaveBeenCalledWith({
      trigger: 'spell_cast',
      reactor_character_id: 'char-1',
      options: [{ type: 'counterspell' }],
    })
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
  })

  it('normalizes ai-turn spell reaction prompts using the caster target', async () => {
    getCombatMock.mockResolvedValueOnce({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      turn_states: {
        'char-1': { reaction_used: false },
      },
      player_can_react: true,
      reaction_prompt: {
        trigger: 'spell_cast',
        caster_id: 'enemy-mage',
        options: [{ type: 'counterspell' }],
      },
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(aiTurnMock).not.toHaveBeenCalled()
    expect(deps.setReactionPrompt).toHaveBeenCalledWith({
      trigger: 'spell_cast',
      caster_id: 'enemy-mage',
      reactor_character_id: 'char-1',
      target_id: 'enemy-mage',
      options: [{ type: 'counterspell', target_id: 'enemy-mage' }],
    })
  })

  it('quietly stops when the backend rejects a stale ai turn token', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    aiTurnMock.mockRejectedValue(new Error('AI turn token is stale; refresh combat state'))

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(aiTurnMock).toHaveBeenCalledWith('sess-1', '1:0:enemy-1', 'battle-1')
    expect(deps.addLog).not.toHaveBeenCalled()
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('never submits a new AI turn while a saved request is awaiting explicit recovery', async () => {
    sessionStorage.setItem('ai-turn-command:user-1:sess-1', JSON.stringify({ combat_id: 'old', expected_turn_token: '1:0:enemy' }))
    const { result, deps } = renderAiTurns()
    await act(async () => result.current.triggerAiTurn())
    expect(deps.loadCombatSnapshot).not.toHaveBeenCalled()
    expect(aiTurnMock).not.toHaveBeenCalled()
  })

  it('retains a successful exit if its confirmation snapshot fails', async () => {
    const combat = { combat_id: 'b', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'enemy', is_player: false }] }
    const load = vi.fn().mockResolvedValueOnce({ combat }).mockRejectedValueOnce(new Error('lost GET'))
    aiTurnMock.mockResolvedValue({ combat_over: true, outcome: 'victory' })
    const { result, deps } = renderAiTurns({ loadCombatSnapshot: load })
    await act(async () => result.current.triggerAiTurn())
    expect(JSON.parse(aiTurnCommands.pending('sess-1', 'user-1'))).toEqual({ combat_id: 'b', expected_turn_token: '1:0:enemy' })
    expect(deps.setCombatOver).not.toHaveBeenCalled()
    await act(async () => result.current.triggerAiTurn())
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
  })

  it('does not end a newer battlefield when confirming an old successful AI exit', async () => {
    const old = { combat_id: 'old', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'enemy', is_player: false }] }
    const newer = { combat_id: 'new', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'char-1', is_player: true }] }
    const load = vi.fn().mockResolvedValueOnce({ combat: old }).mockResolvedValue({ combat: newer })
    aiTurnMock.mockResolvedValue({ combat_over: true, outcome: 'victory', narration: 'old result' })
    const ended = vi.fn()
    const { result, deps } = renderAiTurns({ loadCombatSnapshot: load, onCombatEnded: ended })
    await act(async () => result.current.triggerAiTurn())
    expect(deps.setCombat).not.toHaveBeenCalled()
    expect(deps.setCombatOver).not.toHaveBeenCalled()
    expect(ended).not.toHaveBeenCalled()
    expect(aiTurnCommands.pending('sess-1', 'user-1')).toBeNull()
  })
})
