import { renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const {
  captures,
  confirmCuttingWordsCheckMock,
  loadCombatMock,
  staleCuttingWordsApiMock,
} = vi.hoisted(() => ({
  loadCombatMock: vi.fn(),
  staleCuttingWordsApiMock: vi.fn(),
  confirmCuttingWordsCheckMock: vi.fn(),
  captures: {
    pageActionsArgs: null,
    flowArgs: null,
    flowOverrides: {},
    flowResult: null,
  },
}))

vi.mock('../useWebSocket', () => ({
  useWebSocket: () => ({ connected: true, status: 'connected' }),
}))

vi.mock('../useCombatSkillBar', () => ({
  useCombatSkillBar: () => ({ skills: [] }),
}))

vi.mock('../useCombatSpells', () => ({
  useCombatSpells: () => ({ spells: [] }),
}))

vi.mock('../useCombatDerivedState', () => ({
  useCombatDerivedState: () => ({
    canActThisTurn: true,
    entities: {},
    entityPositions: {},
    playerPos: null,
  }),
}))

vi.mock('../useCombatFlowHandlers', () => ({
  useCombatFlowHandlers: (args) => {
    captures.flowArgs = args
    const flow = {
    loadCombat: loadCombatMock,
    loadSessionSnapshot: vi.fn(),
    handleEndTurn: vi.fn(),
    handleDelayTurn: vi.fn(),
    handleAttack: vi.fn(),
    handleCastSpell: vi.fn(),
    handleEndConcentration: vi.fn(),
    handleDeathSave: vi.fn(),
    handleSmite: vi.fn(),
    handleReaction: vi.fn(),
    handleCancelReaction: vi.fn(),
    handleLegendaryAction: vi.fn(),
    handleSkipLegendaryAction: vi.fn(),
    handleLairAction: vi.fn(),
    handleSkipLairAction: vi.fn(),
    handleManeuver: vi.fn(),
    handleClassFeature: vi.fn(),
    handleHealingPotion: vi.fn(),
    handleDodge: vi.fn(),
    handleDash: vi.fn(),
    handleDisengage: vi.fn(),
    ...captures.flowOverrides,
    }
    captures.flowResult = flow
    return flow
  },
}))

vi.mock('../useCombatPrediction', () => ({
  useCombatPrediction: () => null,
}))

vi.mock('../useCombatPageActions', () => ({
  useCombatPageActions: (args) => {
    captures.pageActionsArgs = args
    confirmCuttingWordsCheckMock.mockImplementation(() => staleCuttingWordsApiMock())
    return {
      onWsEvent: vi.fn(),
      onSkillClick: vi.fn(),
      handleMoveTo: vi.fn(),
      handleHelpTarget: vi.fn(),
      handleInspectTarget: vi.fn(),
      handleSpellHover: vi.fn(),
      cuttingWordsConfirm: { actionType: 'grapple' },
      confirmCuttingWordsCheck: confirmCuttingWordsCheckMock,
      cancelCuttingWordsCheck: vi.fn(),
    }
  },
}))

vi.mock('../useCombatReconnectRefresh', () => ({
  useCombatReconnectRefresh: vi.fn(),
}))

import { useCombatRuntime } from '../useCombatRuntime'

describe('useCombatRuntime', () => {
  it.each([true, false])('refreshes an AI response prompt only when its owner is controlled (%s)', owned => {
    renderRuntime({ page: {
      session: { player: { id: 'hero-1' }, companions: [{ id: 'ally' }],
        controlled_character_ids: owned ? ['hero-1', 'ally'] : ['hero-1'] },
      combat: { turn_order: [{ character_id: 'enemy', is_player: false }], turn_states: {} },
      reactionPrompt: { trigger: 'failed_saving_throw', reactor_character_id: 'ally', pending_reaction_id: 'arrival' },
    } })
    if (owned) expect(loadCombatMock).toHaveBeenCalledWith({ scheduleAi: false })
    else expect(loadCombatMock).not.toHaveBeenCalled()
  })

  it('reloads paired resources when a realtime prompt selects another controlled character', () => {
    renderRuntime({ page: {
      session: { player: { id: 'hero-1' }, companions: [{ id: 'caster' }], controlled_character_ids: ['hero-1', 'caster'] },
      combat: { turn_order: [{ character_id: 'hero-1', is_player: true }], turn_states: {
        caster: { pending_spell_reaction: { trigger: 'spell_cast', caster_id: 'enemy' } },
      } },
    } })
    expect(loadCombatMock).toHaveBeenCalledWith({ scheduleAi: false })
  })

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    captures.pageActionsArgs = null
    captures.flowArgs = null
    captures.flowOverrides = {}
    captures.flowResult = null
  })

  it('blocks new actions and AI while an end command result is unknown, but permits its recovery', () => {
    const key = 'combat-return-command:concentration:sess-1:party'
    sessionStorage.setItem(key, JSON.stringify({ body: { request_id: 'old', combat_id: 'c' } }))
    captures.flowOverrides = { concentrationNeedsRecovery: true }
    const { result, page } = renderRuntime()
    result.current.actions.handleEndTurn()
    expect(captures.flowResult.handleEndTurn).not.toHaveBeenCalled()
    expect(page.setError).toHaveBeenCalledWith('请先确认上次结束专注或结束战斗的结果。')
    expect(captures.flowArgs.canDriveAiTurnsNow()).toBe(false)
    result.current.actions.handleEndConcentration()
    expect(captures.flowResult.handleEndConcentration).toHaveBeenCalledOnce()
    sessionStorage.removeItem(key)
    expect(captures.flowArgs.canDriveAiTurnsNow()).toBe(true)
  })

  it.each(['end', 'concentration'])('keeps %s recovery available when reload or WS sees a deleted combat', kind => {
    const navigate = vi.fn()
    const key = `combat-return-command:${kind}:sess-1:party`
    sessionStorage.setItem(key, JSON.stringify({body: {request_id: 'original', combat_id: 'old-combat'}}))
    const {page} = renderRuntime({navigate})
    captures.flowArgs.onCombatEnded('ended')
    expect(page.setCombat).toHaveBeenCalledWith(null)
    expect(page.setCombatOver).toHaveBeenCalledWith('ended')
    expect(navigate).not.toHaveBeenCalled()
    expect(JSON.parse(sessionStorage.getItem(key)).body.request_id).toBe('original')
    sessionStorage.removeItem(key)
    captures.flowArgs.onCombatEnded('ended')
    expect(navigate).toHaveBeenCalledWith('/adventure/sess-1')
  })

  it('allows the pending attack maneuver choice while blocking unrelated actions', () => {
    captures.flowOverrides = { attackNeedsRecovery: true, reactionNeedsRecovery: true }
    const { result, page } = renderRuntime()
    result.current.actions.handleReaction('precision_attack')
    result.current.actions.handleCancelReaction({ pending_reaction_id: 'precision-1' })
    expect(captures.flowResult.handleReaction).toHaveBeenCalledWith('precision_attack')
    expect(captures.flowResult.handleCancelReaction).toHaveBeenCalledWith({ pending_reaction_id: 'precision-1' })
    result.current.actions.handleEndTurn()
    expect(captures.flowResult.handleEndTurn).not.toHaveBeenCalled()
    expect(page.setError).toHaveBeenCalledWith('请先继续结算攻击')
  })

  it('recovers the original maneuver even when a newer attack is waiting', () => {
    captures.flowOverrides = { maneuverNeedsRecovery: true, attackNeedsRecovery: true }
    const { result, page } = renderRuntime()
    result.current.actions.handleManeuver()
    expect(captures.flowResult.handleManeuver).toHaveBeenCalledOnce()
    result.current.actions.handleEndTurn()
    expect(captures.flowResult.handleEndTurn).not.toHaveBeenCalled()
    expect(page.setError).toHaveBeenCalledWith('请先取回上次战技的结果。')
  })

  function renderRuntime(overrides = {}) {
    const page = {
      combat: {
        current_turn_index: 0,
        turn_order: [{ character_id: 'hero-1', is_player: true }],
      },
      setCombat: vi.fn(),
      isProcessing: false,
      setIsProcessing: vi.fn(),
      combatOver: null,
      setCombatOver: vi.fn(),
      spellModalOpen: false,
      setSpellModalOpen: vi.fn(),
      spellQuickPick: null,
      setSpellQuickPick: vi.fn(),
      playerSpellSlots: {},
      playerKnownSpells: [],
      playerCantrips: [],
      playerId: 'hero-1',
      turnState: {},
      setTurnState: vi.fn(),
      smitePrompt: null,
      setSmitePrompt: vi.fn(),
      playerClass: 'Fighter',
      playerLevel: 5,
      classResources: {},
      useLuckyAttack: false,
      setUseLuckyAttack: vi.fn(),
      useBardicAttack: false,
      setUseBardicAttack: vi.fn(),
      useBardicDeathSave: false,
      setUseBardicDeathSave: vi.fn(),
      useBardicEndSave: false,
      setUseBardicEndSave: vi.fn(),
      useBardicSpellSave: false,
      setUseBardicSpellSave: vi.fn(),
      playerSubclass: '',
      playerSubclassEffects: {},
      maneuverModalOpen: false,
      setManeuverModalOpen: vi.fn(),
      reactionPrompt: null,
      setReactionPrompt: vi.fn(),
      legendaryActionPrompt: null,
      setLegendaryActionPrompt: vi.fn(),
      lairActionPrompt: null,
      setLairActionPrompt: vi.fn(),
      session: {},
      setSession: vi.fn(),
      setError: vi.fn(),
      aiTimer: { current: null },
      processingRef: { current: false },
      ...overrides.page,
    }
    const targeting = {
      selectedTarget: null,
      setSelectedTarget: vi.fn(),
      moveMode: false,
      setMoveMode: vi.fn(),
      helpMode: false,
      isRanged: false,
      showThreat: false,
      aoePreview: null,
      setAoePreview: vi.fn(),
      aoeHover: null,
      setAoeHover: vi.fn(),
      aoeLockedCenter: null,
      setAoeLockedCenter: vi.fn(),
      setHelpMode: vi.fn(),
      clearAoePreview: vi.fn(),
      ...overrides.targeting,
    }
    const log = {
      logs: [],
      logsEndRef: { current: null },
      addLog: vi.fn(),
      ...overrides.log,
    }
    const revisionSync = overrides.revisionSync || {
      dispatchEvent: vi.fn((event, options) => options?.apply?.(event)),
      syncStatus: {
        session: { state: 'ready', message: '' },
        combat: { state: 'ready', message: '' },
      },
      isDomainBlocked: vi.fn(() => false),
    }
    const refreshRoom = overrides.refreshRoom || vi.fn()

    return {
      page,
      targeting,
      log,
      revisionSync,
      refreshRoom,
      ...renderHook(() => useCombatRuntime({
        sessionId: 'sess-1',
        room: overrides.room || null,
        setRoom: vi.fn(),
        refreshRoom,
        myUserId: 'user-1',
        myCharacterId: null,
        showDice: vi.fn(),
        page,
        targeting,
        log,
        navigate: overrides.navigate || vi.fn(),
        revisionSync,
      })),
    }
  }

  it('passes boss control prompt setters into websocket page actions', () => {
    const { page } = renderRuntime()

    expect(captures.pageActionsArgs).toMatchObject({
      setReactionPrompt: page.setReactionPrompt,
      setLairActionPrompt: page.setLairActionPrompt,
      setLegendaryActionPrompt: page.setLegendaryActionPrompt,
    })
  })

  it('shares the provided revision coordinator with combat loaders', () => {
    const { result, revisionSync } = renderRuntime()

    expect(captures.flowArgs.revisionSync).toBe(revisionSync)
    expect(result.current.loadSessionSnapshot).toEqual(expect.any(Function))
  })

  it('blocks multiplayer combat while the authoritative room snapshot is pending', () => {
    const { result } = renderRuntime({
      page: { session: { is_multiplayer: true } },
    })

    expect(result.current.combatSyncBlocked).toBe(true)
    expect(result.current.combatSyncBlockedReason).toContain('房间状态')
    expect(captures.flowArgs.isSyncBlocked()).toBe(true)
  })

  it('does not resume a ready Cutting Words action after revision sync becomes blocked', () => {
    let blocked = false
    const revisionSync = {
      dispatchEvent: vi.fn((event, options) => options?.apply?.(event)),
      syncStatus: {
        session: { state: 'ready', message: '' },
        combat: { state: 'ready', message: '' },
      },
      isDomainBlocked: vi.fn(() => blocked),
    }
    const { page, result, rerender } = renderRuntime({
      page: { session: { is_multiplayer: true } },
      room: { session_id: 'sess-1', members: [] },
      revisionSync,
    })

    expect(result.current.cuttingWordsConfirm).toEqual({ actionType: 'grapple' })
    blocked = true
    revisionSync.syncStatus.combat = { state: 'syncing', message: 'Refreshing combat' }
    rerender()

    result.current.actions.confirmCuttingWordsCheck()

    expect(confirmCuttingWordsCheckMock).not.toHaveBeenCalled()
    expect(staleCuttingWordsApiMock).not.toHaveBeenCalled()
    expect(page.setError).toHaveBeenCalledWith(result.current.combatSyncBlockedReason)
  })

  it('exposes current AI driver authority across host transfers', () => {
    const room = {
      host_user_id: 'other-user',
      members: [
        { user_id: 'other-user', is_online: true },
        { user_id: 'user-1', is_online: true },
      ],
    }
    const { result, rerender } = renderRuntime({ room })
    const canDriveAiTurnsNow = captures.flowArgs.canDriveAiTurnsNow

    expect(result.current.canDriveAiTurns).toBe(false)
    expect(canDriveAiTurnsNow()).toBe(false)

    room.host_user_id = 'user-1'
    rerender()
    expect(result.current.canDriveAiTurns).toBe(true)
    expect(canDriveAiTurnsNow()).toBe(true)
    expect(loadCombatMock).toHaveBeenCalledWith({ scheduleAi: true })

    room.host_user_id = 'other-user'
    rerender()
    expect(result.current.canDriveAiTurns).toBe(false)
    expect(canDriveAiTurnsNow()).toBe(false)
  })
})
