import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'

vi.mock('../../api/client', () => ({
  gameApi: {
    action: vi.fn(),
    getSession: vi.fn().mockResolvedValue({ player: null, companions: [] }),
    rest: vi.fn(),
    saveCheckpoint: vi.fn(),
    generateJournal: vi.fn(),
    useExplorationReaction: vi.fn(),
  },
  charactersApi: {
    prepareSpells: vi.fn(),
  },
}))

import { charactersApi, gameApi } from '../../api/client'
import { formatRestSummary, useAdventureActions } from '../useAdventureActions'


function makeDeps(overrides = {}) {
  return {
    sessionId: 'sess-1',
    playerId: 'char-1',
    userId: 'user-1',
    sessionRevision: 1,
    isLoading: false,
    input: '我撬开后门。',
    inputRef: { current: { focus: vi.fn() } },
    companions: [],
    navigate: vi.fn(),
    addLog: vi.fn(),
    setChoices: vi.fn(),
    setError: vi.fn(),
    setInput: vi.fn(),
    setIsLoading: vi.fn(),
    setJournalLoading: vi.fn(),
    setJournalText: vi.fn(),
    setPendingExplorationReaction: vi.fn(),
    setPendingCheck: vi.fn(),
    setPlayer: vi.fn(),
    setPrepareOpen: vi.fn(),
    setRestOpen: vi.fn(),
    setSession: vi.fn(),
    setCompanions: vi.fn(),
    loadSession: vi.fn().mockResolvedValue({ player: null, companions: [] }),
    buildDialogueQueue: vi.fn().mockReturnValue([{ role: 'dm', text: '后巷门锁弹开。' }]),
    enterDialogueStage: vi.fn(),
    rollPending: vi.fn(),
    ...overrides,
  }
}


beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
})


describe('useAdventureActions', () => {
  it('blocks an absent actor without blocking a checkpoint or a journal', async () => {
    const deps = makeDeps({ actorBlockedReason: '角色已放逐离场，请切换至在场队员。' })
    gameApi.saveCheckpoint.mockResolvedValueOnce({ ok: true })
    gameApi.generateJournal.mockResolvedValueOnce({ journal: '保留的冒险记录' })
    const { result } = renderHook(() => useAdventureActions(deps))
    await act(async () => {
      await result.current.handleAction()
      await result.current.handleDiceRoll()
      await result.current.handleCheckpoint()
      await result.current.handleGenerateJournal()
    })
    expect(gameApi.action).not.toHaveBeenCalled()
    expect(deps.rollPending).not.toHaveBeenCalled()
    expect(deps.setError).toHaveBeenCalledWith(deps.actorBlockedReason)
    expect(gameApi.saveCheckpoint).toHaveBeenCalledWith('sess-1')
    expect(gameApi.generateJournal).toHaveBeenCalledWith('sess-1')
  })
  it('recovers the original exploration die choice after an unknown response and remount', async () => {
    gameApi.useExplorationReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ narrative: '豁免成功', dice_display: [], exploration_reaction_prompt: { id: 'fall-2', type: 'feather_fall' } })
    const deps = makeDeps()
    const prompt = { id: 'save-1', type: 'indomitable', reactor_character_id: 'fighter',
      options: [{ type: 'indomitable', indomitable_die: 'other' }] }
    const first = renderHook(() => useAdventureActions(deps))
    await act(async () => first.result.current.handleExplorationReaction('indomitable', prompt, prompt.options[0]))
    const original = gameApi.useExplorationReaction.mock.calls[0]
    expect(original).toEqual(['sess-1', 'indomitable', 'fighter', 'save-1', { indomitableDie: 'other' }])
    expect(first.result.current.explorationReactionRetry).toEqual({ ...prompt, retry_pending: true })
    first.unmount()
    const restored = renderHook(() => useAdventureActions(deps))
    expect(restored.result.current.explorationReactionRetry.id).toBe('save-1')
    await act(async () => restored.result.current.handleExplorationReaction('decline', { id: 'new-prompt' }))
    expect(gameApi.useExplorationReaction.mock.calls[1]).toEqual(original)
    expect(restored.result.current.explorationReactionRetry).toBeNull()
    expect(deps.setPendingExplorationReaction).toHaveBeenLastCalledWith({ id: 'fall-2', type: 'feather_fall' })
  })

  it.each([
    ['absorb_elements', undefined], ['absorb_elements', 'subtle'], ['counterspell', undefined], ['counterspell', 'subtle'],
  ])('replays the same %s slot and mode (%s) after a lost response', async (reactionType, metamagic) => {
    gameApi.useExplorationReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ narrative: '返场危险已结算' })
    const deps = makeDeps()
    const saved = { id: 'world-reaction', type: reactionType, reactor_character_id: 'wizard' }
    const first = renderHook(() => useAdventureActions(deps))
    await act(async () => first.result.current.handleExplorationReaction(reactionType, saved,
      { spell_slot_level: 3, ...(metamagic ? { metamagic } : {}) }))
    first.unmount()
    const restored = renderHook(() => useAdventureActions(deps))
    await act(async () => restored.result.current.handleExplorationReaction())
    const command = ['sess-1', reactionType, 'wizard', 'world-reaction', { spellSlotLevel: 3,
      ...(metamagic ? { metamagic } : {}) }]
    expect(gameApi.useExplorationReaction.mock.calls).toEqual([command, command])
    expect(restored.result.current.explorationReactionRetry).toBeNull()
  })

  it('retries the original exploration Magic Initiate Absorb Elements source without its display tier', async () => {
    const next = { id: 'later-counter', type: 'counterspell', reactor_character_id: 'other' }
    gameApi.useExplorationReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ exploration_reaction_prompt: next })
    const deps = makeDeps()
    const prompt = { id: 'paid-absorb', type: 'absorb_elements', reactor_character_id: 'wizard' }
    const first = renderHook(() => useAdventureActions(deps))
    await act(async () => first.result.current.handleExplorationReaction('absorb_elements', prompt,
      { absorb_elements_source: 'magic_initiate', spell_slot_level: 1 }))
    first.unmount()
    const restored = renderHook(() => useAdventureActions(deps))
    expect(restored.result.current.explorationReactionRetry.id).toBe('paid-absorb')
    await act(async () => restored.result.current.handleExplorationReaction('absorb_elements',
      { ...prompt, id: 'different-prompt', reactor_character_id: 'different-wizard' }, { spell_slot_level: 1, metamagic: 'subtle' }))
    const original = ['sess-1', 'absorb_elements', 'wizard', 'paid-absorb', { absorbElementsSource: 'magic_initiate' }]
    expect(gameApi.useExplorationReaction.mock.calls).toEqual([original, original])
    expect(restored.result.current.explorationReactionRetry).toBeNull()
    expect(deps.setPendingExplorationReaction).toHaveBeenLastCalledWith(next)
  })

  it.each(['counterspell', 'absorb_elements'])(
    'replays the same Subtle exploration Shield feat choice and preserves the %s follow-on',
    async type => {
      const next = { id: 'after-shield', type, reactor_character_id: 'other' }
      gameApi.useExplorationReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
        .mockResolvedValueOnce({ reaction_type: 'shield', reaction_effect: { blocked_attack: false, new_ac: 18 },
          narrative: '原陷阱攻击待结算。', exploration_reaction_prompt: next })
      const deps = makeDeps()
      const saved = { id: 'shield-trap', type: 'shield', reactor_character_id: 'wizard' }
      const first = renderHook(() => useAdventureActions(deps))
      await act(async () => first.result.current.handleExplorationReaction('shield', saved,
        { shield_source: 'magic_initiate', metamagic: 'subtle' }))
      expect(first.result.current.explorationReactionRetry).toEqual({ ...saved, retry_pending: true })
      first.unmount()
      const restored = renderHook(() => useAdventureActions(deps))
      await act(async () => restored.result.current.handleExplorationReaction('shield',
        { ...saved, id: 'different-prompt', reactor_character_id: 'different-actor' }, { spell_slot_level: 1 }))
      const original = ['sess-1', 'shield', 'wizard', 'shield-trap', { shieldSource: 'magic_initiate', metamagic: 'subtle' }]
      expect(gameApi.useExplorationReaction.mock.calls).toEqual([original, original])
      expect(deps.setPendingExplorationReaction).toHaveBeenLastCalledWith(next)
      expect(deps.buildDialogueQueue).toHaveBeenLastCalledWith('原陷阱攻击待结算。', undefined, [])
      expect(restored.result.current.explorationReactionRetry).toBeNull()
    },
  )

  it.each([
    [undefined, undefined], ['subtle', undefined], ['subtle', 'magic_initiate'],
  ])('keeps the original Feather Fall group, mode (%s), and source (%s) after a lost response', async (metamagic, source) => {
    gameApi.useExplorationReaction.mockReset().mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ narrative: '羽落术已施放' })
    const deps = makeDeps()
    const saved = { id: 'fall-group', type: 'feather_fall', reactor_character_id: 'wizard' }
    const first = renderHook(() => useAdventureActions(deps))
    await act(async () => first.result.current.handleExplorationReaction('feather_fall', saved,
      { target_ids: ['second', 'third'], ...(metamagic ? { metamagic, spell_slot_level: 1 } : {}),
        ...(source ? { feather_fall_source: source } : {}) }))
    first.unmount()
    const restored = renderHook(() => useAdventureActions(deps))
    await act(async () => restored.result.current.handleExplorationReaction('feather_fall', saved,
      { target_ids: ['first'] }))
    const command = ['sess-1', 'feather_fall', 'wizard', 'fall-group', { targetIds: ['second', 'third'],
      ...(metamagic ? { metamagic } : {}), ...(source ? { featherFallSource: source } : {}),
      ...(metamagic && !source ? { spellSlotLevel: 1 } : {}) }]
    expect(gameApi.useExplorationReaction.mock.calls).toEqual([command, command])
    expect(restored.result.current.explorationReactionRetry).toBeNull()
  })

  it('clears an unauthorized saved exploration choice without changing its decision', async () => {
    gameApi.useExplorationReaction.mockReset().mockRejectedValue(Object.assign(new Error('控制者已变化'), { status: 403 }))
    const deps = makeDeps()
    const hook = renderHook(() => useAdventureActions(deps))
    await act(async () => hook.result.current.handleExplorationReaction('decline', { id: 'save-1', reactor_character_id: 'fighter' }))
    expect(hook.result.current.explorationReactionRetry).toBeNull()
    expect(deps.loadSession).toHaveBeenCalledOnce()
  })

  it('clears a stale error and presents the authoritative rest result', async () => {
    const restResult = { status: 'interrupted', rest_type: 'short', interrupted: true, elapsed_minutes: 27, interruption_reason: '雾潮抵达', characters: [] }
    gameApi.rest.mockResolvedValueOnce(restResult)
    const deps = makeDeps({ onRestResult: vi.fn() })
    const { result } = renderHook(() => useAdventureActions(deps))
    await act(async () => { await result.current.handleRest('short') })
    expect(deps.setError).toHaveBeenCalledWith('')
    expect(deps.onRestResult).toHaveBeenCalledWith(restResult)
    expect(deps.addLog).toHaveBeenCalledWith('system', expect.stringContaining('经过 27 分钟'), 'system')
    expect(deps.loadSession).toHaveBeenCalledOnce()
  })
  it('restores a free-action draft after an HTTP failure without clearing pending checks', async () => {
    gameApi.action.mockRejectedValueOnce(new Error('DM output rejected'))
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))
    await act(async () => { await result.current.handleAction() })
    expect(deps.setInput).toHaveBeenLastCalledWith(deps.input)
    expect(deps.setPendingCheck).not.toHaveBeenCalled()
  })

  it('refreshes full session snapshots through the injected guarded loader', async () => {
    gameApi.action.mockResolvedValue({
      type: 'exploration',
      narrative: 'The guarded refresh follows.',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction()
    })

    expect(deps.loadSession).toHaveBeenCalledTimes(1)
    expect(gameApi.getSession).not.toHaveBeenCalled()
  })

  it('attaches HTTP action visibility to DM theatre segments', async () => {
    const visibility = { scope: 'group', group_id: 'alley', visible_to_user_ids: ['me'] }
    gameApi.action.mockResolvedValue({
      type: 'exploration',
      narrative: '后巷门锁弹开。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
      visibility,
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction()
    })

    expect(deps.enterDialogueStage).toHaveBeenCalledWith([
      { role: 'dm', text: '后巷门锁弹开。', visibility },
    ])
  })

  it('sends an idempotency key with adventure actions', async () => {
    gameApi.action.mockResolvedValue({
      type: 'exploration',
      narrative: '鍚庨棬寮€浜嗐€?',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction(undefined, { idempotencyKey: 'fixed-action-key' })
    })

    expect(gameApi.action).toHaveBeenCalledWith(expect.objectContaining({
      session_id: 'sess-1',
      action_text: deps.input.trim(),
      action_source: 'human_input',
      idempotency_key: 'fixed-action-key',
    }))
  })

  it('keeps existing prompts and restores input when the DM response is retryable', async () => {
    gameApi.action.mockResolvedValue({
      type: 'llm_error',
      narrative: 'AI DM temporarily failed; retry the same action.',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
      retryable: true,
      errors: [{ code: 'llm_unavailable', detail: 'temporary outage' }],
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction(undefined, { idempotencyKey: 'retryable-key' })
    })

    expect(deps.setInput).toHaveBeenCalledWith('')
    expect(deps.setInput).toHaveBeenCalledWith(deps.input.trim())
    expect(deps.setError).toHaveBeenCalledWith('')
    expect(deps.addLog).toHaveBeenCalledTimes(1)
    expect(deps.addLog).toHaveBeenCalledWith('player', deps.input.trim(), 'narrative')
    expect(deps.setPendingCheck).not.toHaveBeenCalled()
    expect(deps.setChoices).not.toHaveBeenCalled()
    expect(deps.enterDialogueStage).not.toHaveBeenCalled()
    expect(gameApi.getSession).not.toHaveBeenCalled()
  })

  it('attaches multiplayer table reason to DM theatre segments', async () => {
    gameApi.action.mockResolvedValue({
      type: 'multiplayer_table',
      narrative: '镜头转向酒馆组，请酒馆组玩家先行动。',
      table_reason: '酒馆组已有待处理行动，玩家明确要求切镜头。',
      table_decision: {
        decision: 'switch_focus',
        reason_code: 'switch_focus',
        target_group_id: 'tavern',
      },
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    const deps = makeDeps({
      buildDialogueQueue: vi.fn().mockReturnValue([{ role: 'dm', text: '镜头转向酒馆组，请酒馆组玩家先行动。' }]),
    })
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction()
    })

    expect(deps.enterDialogueStage).toHaveBeenCalledWith([
      {
        role: 'dm',
        text: '镜头转向酒馆组，请酒馆组玩家先行动。',
        table_reason: '酒馆组已有待处理行动，玩家明确要求切镜头。',
        table_decision: {
          decision: 'switch_focus',
          reason_code: 'switch_focus',
          target_group_id: 'tavern',
        },
      },
    ])
  })

  it('blocks action submission when the caller reports multiplayer sync is unavailable', async () => {
    gameApi.action.mockResolvedValue({
      type: 'exploration',
      narrative: '这段不应该出现。',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
    })
    const deps = makeDeps({
      actionBlockedReason: '房间正在重新同步，请恢复连接后再发言。',
    })
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction()
    })

    expect(gameApi.action).not.toHaveBeenCalled()
    expect(deps.setError).toHaveBeenCalledWith('房间正在重新同步，请恢复连接后再发言。')
    expect(deps.setInput).not.toHaveBeenCalled()
    expect(deps.addLog).not.toHaveBeenCalled()
    expect(deps.inputRef.current.focus).toHaveBeenCalledTimes(1)
  })

  it('stores an exploration reaction prompt returned by the action endpoint', async () => {
    const prompt = {
      type: 'feather_fall',
      reactor_character_id: 'bard-1',
      target_character_id: 'rogue-1',
    }
    gameApi.action.mockResolvedValue({
      type: 'exploration',
      narrative: 'The floor gives way.',
      companion_reactions: '',
      dice_display: [],
      player_choices: [],
      needs_check: { required: false },
      combat_triggered: false,
      combat_ended: false,
      exploration_reaction_prompt: prompt,
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleAction()
    })

    expect(deps.setPendingExplorationReaction).toHaveBeenCalledWith(prompt)
    expect(deps.setChoices).toHaveBeenCalledWith([])
  })

  it('submits exploration Feather Fall reactions and logs backend dice rows', async () => {
    gameApi.useExplorationReaction.mockResolvedValue({
      type: 'exploration_reaction',
      narrative: 'Lyra casts Feather Fall.',
      companion_reactions: '',
      dice_display: [{
        kind: 'reaction',
        reaction_type: 'feather_fall',
        label: 'Feather Fall reaction',
        spell_name: 'Feather Fall',
        slot_level: '1st',
        damage_prevented: 9,
      }],
      player_choices: [],
      needs_check: { required: false },
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))
    const prompt = { id: 'fall-1', reactor_character_id: 'bard-1' }

    await act(async () => {
      await result.current.handleExplorationReaction('feather_fall', prompt)
    })

    expect(gameApi.useExplorationReaction).toHaveBeenCalledWith('sess-1', 'feather_fall', 'bard-1', 'fall-1')
    expect(deps.setPendingExplorationReaction).toHaveBeenCalledWith(null)
    expect(deps.addLog).toHaveBeenCalledWith(
      'dice',
      expect.stringContaining('Feather Fall reaction'),
      'dice',
      { dice_result: expect.objectContaining({ reaction_type: 'feather_fall' }) },
    )
    expect(deps.enterDialogueStage).toHaveBeenCalledWith([
      expect.objectContaining({ role: 'dm' }),
    ])
    expect(deps.loadSession).toHaveBeenCalledTimes(1)
    expect(gameApi.getSession).not.toHaveBeenCalled()
  })

  it('submits declined exploration Feather Fall reactions and logs saved trap dice', async () => {
    gameApi.useExplorationReaction.mockResolvedValue({
      type: 'exploration_reaction',
      action: 'reaction_declined',
      narrative: 'Lyra lets the Feather Fall window pass.',
      companion_reactions: '',
      dice_display: [{
        kind: 'damage',
        label: 'Gatehouse drop shaft damage',
        raw: 6,
        total: 6,
        outcome: 'damage',
      }],
      player_choices: [],
      needs_check: { required: false },
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))
    const prompt = { id: 'fall-1', reactor_character_id: 'bard-1' }

    await act(async () => {
      await result.current.handleExplorationReaction('decline', prompt)
    })

    expect(gameApi.useExplorationReaction).toHaveBeenCalledWith('sess-1', 'decline', 'bard-1', 'fall-1')
    expect(deps.setPendingExplorationReaction).toHaveBeenCalledWith(null)
    expect(deps.addLog).toHaveBeenCalledWith(
      'dice',
      expect.stringContaining('Gatehouse drop shaft damage'),
      'dice',
      { dice_result: expect.objectContaining({ label: 'Gatehouse drop shaft damage' }) },
    )
    expect(deps.enterDialogueStage).toHaveBeenCalledWith([
      expect.objectContaining({ role: 'dm' }),
    ])
    expect(deps.loadSession).toHaveBeenCalledTimes(1)
    expect(gameApi.getSession).not.toHaveBeenCalled()
  })

  it('refreshes stale exploration prompts through the guarded loader after a failed reaction submit', async () => {
    gameApi.useExplorationReaction.mockRejectedValue(new Error('No pending exploration reaction'))
    const deps = makeDeps({
      loadSession: vi.fn().mockResolvedValue({
        player: { id: 'char-1', hp_current: 22 },
        companions: [],
        game_state: {},
      }),
    })
    const { result } = renderHook(() => useAdventureActions(deps))
    const prompt = { id: 'fall-1', reactor_character_id: 'bard-1' }

    await act(async () => {
      await result.current.handleExplorationReaction('decline', prompt)
    })

    expect(gameApi.useExplorationReaction).toHaveBeenCalledWith('sess-1', 'decline', 'bard-1', 'fall-1')
    expect(deps.loadSession).toHaveBeenCalledTimes(1)
    expect(gameApi.getSession).not.toHaveBeenCalled()
    expect(deps.setPendingExplorationReaction).not.toHaveBeenCalled()
    expect(deps.setError).toHaveBeenCalledWith('No pending exploration reaction')
    expect(deps.addLog).toHaveBeenCalledWith(
      'system',
      'Reaction failed: No pending exploration reaction',
      'system',
    )
  })

  it('keeps preparation open at a saved completion boundary without reporting a new list', async () => {
    const deps = makeDeps()
    const snapshot = { id: 'hero', prepared_spells: ['old'] }
    charactersApi.prepareSpells.mockResolvedValue({ status: 'awaiting_spell_completion',
      pending_activity: { remaining_seconds: 12 }, character_snapshot: snapshot, narration: '备法进度已保存。' })
    const { result } = renderHook(() => useAdventureActions(deps))
    await act(async () => result.current.handlePrepareSpells(['Magic Missile']))
    expect(deps.setPlayer.mock.calls[0][0]({ prepared_spells: ['old'] })).toEqual(snapshot)
    expect(deps.setPrepareOpen).not.toHaveBeenCalled()
    expect(deps.addLog).toHaveBeenCalledWith('system', '备法进度已保存。', 'system')
  })

  it('blocks rest, prepared spells, and checkpoint mutations while multiplayer sync is unavailable', async () => {
    const deps = makeDeps({
      actionBlockedReason: '房间正在重新同步，请恢复连接后再发言。',
    })
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleRest('short')
    })
    await act(async () => {
      await result.current.handlePrepareSpells(['Magic Missile'])
    })
    let checkpointError
    await act(async () => {
      try {
        await result.current.handleCheckpoint()
      } catch (e) {
        checkpointError = e
      }
    })

    expect(gameApi.rest).not.toHaveBeenCalled()
    expect(charactersApi.prepareSpells).not.toHaveBeenCalled()
    expect(gameApi.saveCheckpoint).not.toHaveBeenCalled()
    expect(deps.setRestOpen).not.toHaveBeenCalled()
    expect(deps.setPrepareOpen).not.toHaveBeenCalled()
    expect(checkpointError?.message).toBe('房间正在重新同步，请恢复连接后再发言。')
    expect(deps.setError).toHaveBeenCalledWith('房间正在重新同步，请恢复连接后再发言。')
  })

  it('blocks journal generation while multiplayer sync is unavailable', async () => {
    gameApi.generateJournal.mockResolvedValue({ journal: '这段不应该生成。' })
    const deps = makeDeps({
      actionBlockedReason: '房间正在重新同步，请恢复连接后再发言。',
    })
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleGenerateJournal()
    })

    expect(gameApi.generateJournal).not.toHaveBeenCalled()
    expect(deps.setError).toHaveBeenCalledWith('房间正在重新同步，请恢复连接后再发言。')
    expect(deps.setJournalLoading).not.toHaveBeenCalledWith(true)
    expect(deps.setJournalText).toHaveBeenCalledWith(expect.any(Function))
  })

  it('formats detailed long rest rule results for the adventure log', () => {
    const summary = formatRestSummary({
      characters: [{
        name: 'Aria',
        hp_recovered: 7,
        hp_current: 12,
        hp_max: 12,
        hit_dice_restored: 1,
        hit_dice_remaining: 1,
        hit_dice_total: 3,
        slots_restored: { '1st': 2 },
        exhaustion_level_before: 2,
        exhaustion_level_after: 1,
        conditions_removed: ['poisoned'],
        death_saves_reset: true,
      }],
    }, 'long')

    expect(summary).toContain('Aria HP+7 → 12/12')
    expect(summary).toContain('生命骰+1')
    expect(summary).toContain('剩余 1/3')
    expect(summary).toContain('法术位 1st+2')
    expect(summary).toContain('力竭 2→1')
    expect(summary).toContain('移除 poisoned')
    expect(summary).toContain('重置濒死豁免')
  })

  it('formats short rest hit dice details without hiding no-op cases', () => {
    expect(formatRestSummary({
      characters: [{
        name: 'Borin',
        hp_recovered: 5,
        hp_current: 9,
        hp_max: 12,
        hit_dice_spent: 1,
        hit_die_roll: 3,
        con_mod: 2,
        hit_dice_remaining: 0,
        hit_dice_total: 1,
      }],
    }, 'short')).toContain('生命骰 3+2')

    expect(formatRestSummary({
      characters: [{
        name: 'Celia',
        hp_recovered: 0,
        hp_current: 10,
        hp_max: 10,
        no_healing_needed: true,
        hit_dice_remaining: 1,
        hit_dice_total: 1,
      }],
    }, 'short')).toContain('满血未消耗生命骰')
  })

  it('returns checkpoint save result so the UI can update its explanation', async () => {
    gameApi.saveCheckpoint.mockResolvedValue({
      ok: true,
      campaign_state: { quest_log: [{ quest: '寻找矿工', status: 'active' }] },
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    let checkpoint
    await act(async () => {
      checkpoint = await result.current.handleCheckpoint()
    })

    expect(gameApi.saveCheckpoint).toHaveBeenCalledWith('sess-1')
    expect(checkpoint).toEqual({
      ok: true,
      campaign_state: { quest_log: [{ quest: '寻找矿工', status: 'active' }] },
    })
    expect(deps.addLog).toHaveBeenCalledWith('system', '💾 战役进度已保存', 'system')
  })

  it('reports when checkpoint save has no visible content', async () => {
    gameApi.saveCheckpoint.mockResolvedValue({
      ok: false,
      message: '没有可以存档的内容',
    })
    const deps = makeDeps()
    const { result } = renderHook(() => useAdventureActions(deps))

    await act(async () => {
      await result.current.handleCheckpoint()
    })

    expect(deps.addLog).toHaveBeenCalledWith('system', '存档未更新：没有可以存档的内容', 'system')
  })
})
