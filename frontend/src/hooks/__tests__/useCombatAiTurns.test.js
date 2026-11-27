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
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat, reaction_pending: true,
      ...(privatePrompt ? {} : { turn_states: { 'char-1': { pending_indomitable: prompt } } }) })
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
    expect(deps.loadCombatSnapshot).toHaveBeenCalledTimes(2)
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
      turn_order: [{ character_id: 'knight', is_player: false }], turn_states: {} }).mockResolvedValueOnce(null)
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
    expect(deps.loadCombatSnapshot).toHaveBeenNthCalledWith(1, { throwOnError: true, scheduleAi: false })
    expect(deps.loadCombatSnapshot).toHaveBeenNthCalledWith(2, { throwOnError: true, scheduleAi: false, fresh: true })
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

  it.each(['successor reaction', 'private reaction', 'lair replaced by legendary', 'legendary replaced by lair'])(
    'keeps the confirmed snapshot for %s instead of restoring an older AI receipt window',
    async kind => {
      const combat = { combat_id: 'battle', round_number: 1, current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }] }
      const oldReaction = { trigger: 'incoming_attack', reactor_character_id: 'char-1', pending_reaction_id: 'closed-absorb' }
      const nextReaction = { trigger: 'spell_cast', reactor_character_id: 'char-2', pending_reaction_id: 'next-counter' }
      const oldLair = { source_id: 'used-lair' }
      const nextLair = { source_id: 'next-lair' }
      const oldLegendary = { actor_id: 'used-legendary' }
      const nextLegendary = { actor_id: 'next-legendary' }
      const phase = {
        'successor reaction': [{ reaction_prompt: oldReaction, player_can_react: true },
          { reaction_pending: true, turn_states: { 'char-2': { pending_spell_reaction: nextReaction } } }],
        'private reaction': [{ reaction_prompt: oldReaction, player_can_react: true }, { reaction_pending: true }],
        'lair replaced by legendary': [{ lair_action_prompt: oldLair }, { legendary_action_prompt: nextLegendary }],
        'legendary replaced by lair': [{ legendary_action_prompt: oldLegendary }, { lair_action_prompt: nextLair }],
      }
      const [older, newer] = phase[kind]
      const setReactionPrompt = vi.fn()
      const setLairActionPrompt = vi.fn()
      const setLegendaryActionPrompt = vi.fn()
      const session = { player: { id: 'char-1' }, companions: [{ id: 'char-2' }],
        controlled_character_ids: ['char-1', 'char-2'] }
      const load = vi.fn().mockResolvedValueOnce({ combat, session }).mockImplementation(async () => {
        setReactionPrompt(newer.turn_states ? nextReaction : null)
        setLairActionPrompt(newer.lair_action_prompt ?? null)
        setLegendaryActionPrompt(newer.legendary_action_prompt ?? null)
        return { combat: { ...combat, ...newer }, session }
      })
      aiTurnMock.mockResolvedValue({ actor_id: 'enemy-1', narration: '保存的攻击回执', attack_result: { d20: 12 },
        round_number: 1, next_turn_index: 0, ...older })
      const { result, deps } = renderAiTurns({ loadCombatSnapshot: load, setReactionPrompt, setLairActionPrompt, setLegendaryActionPrompt })

      await act(async () => {
        const turn = result.current.triggerAiTurn()
        await vi.runAllTimersAsync()
        await turn
      })

      expect(setReactionPrompt).toHaveBeenLastCalledWith(newer.turn_states ? nextReaction : null)
      expect(setLairActionPrompt).toHaveBeenLastCalledWith(newer.lair_action_prompt ?? null)
      expect(setLegendaryActionPrompt).toHaveBeenLastCalledWith(newer.legendary_action_prompt ?? null)
      expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ content: '保存的攻击回执',
        dice_result: expect.objectContaining({ attack: { d20: 12 } }) }))
      expect(load).toHaveBeenCalledTimes(2)
      expect(aiTurnMock).toHaveBeenCalledTimes(1)
    },
  )

  it.each([
    ['advances', 2], ['repeats its old receipt', 2], ['advances through two windows', 3],
  ])('resumes the same NPC token once per confirmed closed window (%s)', async (outcome, expectedPosts) => {
    const combat = { combat_id: 'battle', round_number: 1, current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }, { character_id: 'char-1', is_player: true }] }
    const closed = { ...combat, reaction_pending: false }
    const repeats = outcome === 'repeats its old receipt'
    const next = repeats ? closed : { ...combat, current_turn_index: 1 }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValueOnce(closed).mockResolvedValueOnce(closed)
    if (expectedPosts === 3) getCombatMock.mockResolvedValueOnce(closed).mockResolvedValueOnce(closed)
    getCombatMock.mockResolvedValue(next)
    const receipt = { actor_id: 'enemy-1', narration: '保存的攻击回执', round_number: 1, next_turn_index: 0,
      player_can_react: true, reaction_prompt: { trigger: 'incoming_attack', pending_reaction_id: 'closed-absorb',
        reactor_character_id: 'char-1' }, concentration_check: { d20: 12, dc: 10 } }
    aiTurnMock.mockResolvedValueOnce(receipt)
    if (expectedPosts === 3) aiTurnMock.mockResolvedValueOnce({ ...receipt,
      reaction_prompt: { ...receipt.reaction_prompt, pending_reaction_id: 'second-closed-absorb' } })
    aiTurnMock.mockResolvedValue(repeats ? receipt : { actor_id: 'enemy-1', round_number: 1, next_turn_index: 1 })
    const { result, deps } = renderAiTurns()
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

    try {
      await act(async () => {
        const turn = result.current.triggerAiTurn()
        await vi.runAllTimersAsync()
        await turn
      })
      expect(aiTurnMock.mock.calls).toEqual(Array.from({ length: expectedPosts }, () => ['sess-1', '1:0:enemy-1', 'battle']))
      expect(deps.loadCombatSnapshot.mock.calls.filter(([options]) => options.fresh)).toHaveLength(expectedPosts)
      expect(deps.setReactionPrompt).not.toHaveBeenCalledWith(receipt.reaction_prompt)
      expect(deps.showDice).toHaveBeenCalledWith({ faces: 20, result: 12, label: 'CON豁免 DC10' })
      expect(deps.addLog).toHaveBeenCalledWith(expect.objectContaining({ content: '保存的攻击回执' }))
    } finally {
      warn.mockRestore()
    }
  })

  it('pauses the ai loop when the confirmed snapshot contains an open reaction', async () => {
    const combat = {
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    }
    const prompt = { trigger: 'incoming_attack', pending_reaction_id: 'hit', attacker_id: 'enemy-1' }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat, reaction_pending: true,
      turn_states: { 'char-1': { pending_attack_reaction: prompt } } })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: '哥布林',
      narration: '哥布林攻击',
      attack_result: {},
      target_id: 'char-1',
      target_new_hp: 10,
      next_turn_index: 0,
      round_number: 1,
      reaction_prompt: prompt,
      player_can_react: true,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.loadCombatSnapshot).toHaveBeenCalledTimes(2)
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
    expect(deps.setIsProcessing).toHaveBeenLastCalledWith(false)
  })

  it('pauses the ai loop when the confirmed snapshot contains a lair action', async () => {
    const combat = {
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    }
    const lair = { source_id: 'lair-1', source_name: 'Cracked Shrine', actions: [{ id: 'pulse', name: 'Seismic Pulse' }] }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat, lair_action_prompt: lair })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Goblin Boss',
      narration: 'Goblin Boss advances.',
      attack_result: {},
      next_turn_index: 0,
      round_number: 2,
      lair_action_prompt: lair,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.loadCombatSnapshot).toHaveBeenCalledTimes(2)
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
    expect(deps.setCombatOver).not.toHaveBeenCalled()
  })

  it('pauses the ai loop when the confirmed snapshot contains a legendary action', async () => {
    const combat = {
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    }
    const legendary = { actor_id: 'dragon-1', actor_name: 'Dragon', actions: [{ id: 'tail', name: 'Tail Strike' }] }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat, legendary_action_prompt: legendary })
    aiTurnMock.mockResolvedValue({
      actor_id: 'enemy-1',
      actor_name: 'Dragon',
      narration: 'Dragon ends its turn.',
      attack_result: {},
      next_turn_index: 0,
      round_number: 1,
      legendary_action_prompt: legendary,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      await result.current.triggerAiTurn()
    })

    expect(deps.loadCombatSnapshot).toHaveBeenCalledTimes(2)
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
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

  it('keeps another player’s reaction private when the receipt still has the old presenter data', async () => {
    const combat = {
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat, reaction_pending: true })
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

    expect(deps.setReactionPrompt).not.toHaveBeenCalledWith({
      trigger: 'spell_cast',
      reactor_character_id: 'guest-char',
    })
    expect(deps.loadCombatSnapshot).toHaveBeenCalledTimes(2)
    expect(aiTurnMock).toHaveBeenCalledTimes(1)
    expect(deps.setTurnState).not.toHaveBeenCalledWith({ action_used: false })
  })

  it('recognizes a saved per-character reaction without the snapshot summary flag', async () => {
    const combat = {
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      turn_states: {
        'char-1': { reaction_used: false },
      },
    }
    const prompt = { trigger: 'spell_cast', reactor_character_id: 'char-1', options: [{ type: 'counterspell' }] }
    getCombatMock.mockResolvedValueOnce(combat).mockResolvedValue({ ...combat,
      turn_states: { 'char-1': { pending_spell_reaction: prompt } } })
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
      reaction_prompt: prompt,
    })

    const { result, deps } = renderAiTurns()

    await act(async () => {
      const promise = result.current.triggerAiTurn()
      await Promise.resolve()
      await Promise.resolve()
      await vi.runOnlyPendingTimersAsync()
      await promise
    })

    expect(deps.loadCombatSnapshot).toHaveBeenCalledTimes(2)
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
