import { useCallback, useEffect, useRef } from 'react'
import { useWebSocket } from './useWebSocket'
import { useCombatSkillBar } from './useCombatSkillBar'
import { useCombatSpells } from './useCombatSpells'
import { useCombatDerivedState } from './useCombatDerivedState'
import { useCombatFlowHandlers } from './useCombatFlowHandlers'
import { useCombatPrediction } from './useCombatPrediction'
import { useCombatPageActions } from './useCombatPageActions'
import { useCombatReconnectRefresh } from './useCombatReconnectRefresh'
import { COMBAT_GRID } from '../utils/combatPage'
import { canDriveAiCombatTurns } from '../utils/combat'
import { eventRevisionDomain } from '../utils/revisionOrdering'

export function useCombatRuntime({
  sessionId,
  navigate,
  room,
  setRoom,
  refreshRoom,
  myUserId,
  myCharacterId,
  showDice,
  page,
  targeting,
  log,
  revisionSync,
}) {
  const {
    combat,
    setCombat,
    isProcessing,
    setIsProcessing,
    combatOver,
    setCombatOver,
    spellModalOpen,
    setSpellModalOpen,
    spellQuickPick,
    setSpellQuickPick,
    playerSpellSlots,
    playerKnownSpells,
    playerCantrips,
    playerId,
    turnState,
    setTurnState,
    smitePrompt,
    setSmitePrompt,
    playerClass,
    playerLevel,
    classResources,
    setClassResources,
    useLuckyAttack,
    setUseLuckyAttack,
    useBardicAttack,
    setUseBardicAttack,
    useBardicDeathSave,
    setUseBardicDeathSave,
    useBardicEndSave,
    setUseBardicEndSave,
    useBardicSpellSave,
    setUseBardicSpellSave,
    playerSubclass,
    playerSubclassEffects,
    maneuverModalOpen,
    setManeuverModalOpen,
    reactionPrompt,
    setReactionPrompt,
    legendaryActionPrompt,
    setLegendaryActionPrompt,
    lairActionPrompt,
    setLairActionPrompt,
    session,
    setSession,
    setError,
    aiTimer,
    processingRef,
  } = page
  const {
    selectedTarget,
    setSelectedTarget,
    moveMode,
    setMoveMode,
    helpMode,
    isRanged,
    showThreat,
    aoePreview,
    setAoePreview,
    aoeHover,
    setAoeHover,
    aoeLockedCenter,
    setAoeLockedCenter,
    setHelpMode,
    clearAoePreview,
  } = targeting
  const { logs, logsEndRef, addLog } = log
  const syncBlockedRef = useRef(false)
  const isSyncBlocked = useCallback(() => syncBlockedRef.current, [])
  const controlledPlayerId = room && myCharacterId ? myCharacterId : playerId
  const canDriveAiTurns = canDriveAiCombatTurns({ room, myUserId })
  const aiAuthorityRef = useRef(canDriveAiTurns)
  aiAuthorityRef.current = canDriveAiTurns
  const canDriveAiTurnsNow = useCallback(() => aiAuthorityRef.current, [])
  const handleCombatEnded = useCallback((outcome = 'ended') => {
    if (aiTimer.current) {
      clearTimeout(aiTimer.current)
      aiTimer.current = null
    }
    processingRef.current = false
    setIsProcessing(false)
    setCombat(null)
    setTurnState(null)
    setReactionPrompt(null)
    setLegendaryActionPrompt(null)
    setLairActionPrompt(null)
    setCombatOver(outcome)
    setMoveMode(false)
    setHelpMode(false)
    setSelectedTarget(null)
    clearAoePreview()
    setError('')
    navigate?.(`/adventure/${sessionId}`)
  }, [
    aiTimer,
    clearAoePreview,
    navigate,
    processingRef,
    sessionId,
    setCombat,
    setCombatOver,
    setError,
    setHelpMode,
    setIsProcessing,
    setMoveMode,
    setReactionPrompt,
    setLegendaryActionPrompt,
    setLairActionPrompt,
    setSelectedTarget,
    setTurnState,
  ])

  const spells = useCombatSpells(sessionId)
  const skillBarV10 = useCombatSkillBar({
    sessionId,
    playerId: controlledPlayerId,
    refreshKey: playerSpellSlots,
  })
  const prediction = useCombatPrediction({
    sessionId,
    playerId: controlledPlayerId,
    selectedTarget,
    playerClass,
    isRanged,
  })

  const derived = useCombatDerivedState({
    combat,
    room,
    myCharacterId,
    playerId: controlledPlayerId,
    selectedTarget,
    showThreat,
    aoePreview,
    aoeHover,
    aoeLockedCenter,
    spells,
    playerKnownSpells,
    playerCantrips,
    playerClass,
    skillBarV10,
    gridWidth: COMBAT_GRID.width,
    gridHeight: COMBAT_GRID.height,
    viewWidth: COMBAT_GRID.viewWidth,
    viewHeight: COMBAT_GRID.viewHeight,
  })

  const flow = useCombatFlowHandlers({
    sessionId,
    showDice,
    page,
    targeting,
    log,
    controlledPlayerId,
    canActThisTurn: derived.canActThisTurn,
    canDriveAiTurns,
    canDriveAiTurnsNow,
    prediction,
    onCombatEnded: handleCombatEnded,
    revisionSync,
    isSyncBlocked,
  })
  const loadCombat = flow.loadCombat

  const {
    onWsEvent,
    onSkillClick,
    handleMoveTo,
    handleHelpTarget,
    handleInspectTarget,
    handleSpellHover,
    cuttingWordsConfirm,
    confirmCuttingWordsCheck,
    cancelCuttingWordsCheck,
  } = useCombatPageActions({
    sessionId,
    setRoom,
    myCharacterId,
    playerId: controlledPlayerId,
    moveMode,
    helpMode,
    isProcessing,
    setIsProcessing,
    canActThisTurn: derived.canActThisTurn,
    selectedTarget,
    entities: derived.entities,
    entityPositions: derived.entityPositions,
    playerPos: derived.playerPos,
    setError,
    setCombat,
    setTurnState,
    setClassResources,
    setReactionPrompt,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    addLog,
    setSpellModalOpen,
    setSpellQuickPick,
    setHelpMode,
    handleAttack: flow.handleAttack,
    handleDash: flow.handleDash,
    handleDisengage: flow.handleDisengage,
    handleDodge: flow.handleDodge,
    handleHealingPotion: flow.handleHealingPotion,
    handleClassFeature: flow.handleClassFeature,
    setMoveMode,
    setAoePreview,
    setAoeHover,
    setAoeLockedCenter,
    clearAoePreview,
    onLoadCombat: loadCombat,
    onLoadRoom: refreshRoom,
    setCombatOver: page.setCombatOver,
    onCombatEnded: handleCombatEnded,
    showDice,
    combat,
  })
  const previousAiAuthorityRef = useRef(canDriveAiTurns)
  useEffect(() => {
    const gainedAuthority = canDriveAiTurns && !previousAiAuthorityRef.current
    previousAiAuthorityRef.current = canDriveAiTurns
    if (gainedAuthority && !isSyncBlocked()) {
      void loadCombat({ scheduleAi: true })
    }
  }, [canDriveAiTurns, isSyncBlocked, loadCombat])

  const onRevisionedEvent = useCallback((event) => {
    const domain = eventRevisionDomain(event)
    return revisionSync.dispatchEvent(event, {
      apply: onWsEvent,
      refresh: () => domain === 'combat'
        ? loadCombat({ throwOnError: true })
        : refreshRoom({ preserveOnError: true, throwOnError: true }),
    })
  }, [loadCombat, onWsEvent, refreshRoom, revisionSync])

  const isMultiplayerSession = session?.is_multiplayer === true
  const { connected: wsConnected, status: wsStatus } = useWebSocket(
    isMultiplayerSession ? sessionId : null,
    onRevisionedEvent,
  )
  const combatRevisionBlocked = revisionSync.isDomainBlocked('combat')
  const sessionRevisionBlocked = revisionSync.isDomainBlocked('session')
  const combatSyncBlocked = isMultiplayerSession && (
    !room || !wsConnected || combatRevisionBlocked || sessionRevisionBlocked
  )
  syncBlockedRef.current = combatSyncBlocked
  const blockedDomainStatus = combatRevisionBlocked
    ? revisionSync.syncStatus.combat
    : revisionSync.syncStatus.session
  const combatSyncBlockedReason = !combatSyncBlocked
    ? ''
    : !room
      ? '正在加载最新战斗房间状态，请稍候再行动。'
      : !wsConnected
      ? '战斗房间正在重新同步，请恢复连接后再行动。'
      : blockedDomainStatus.state === 'error'
        ? blockedDomainStatus.message || '战斗状态同步失败，请稍后重试。'
        : '正在同步最新战斗状态，请稍候。'
  const visibleWsStatus = wsConnected && (combatRevisionBlocked || sessionRevisionBlocked)
    ? {
        state: 'unavailable',
        label: blockedDomainStatus.state === 'error' ? '同步失败' : '同步中',
        detail: combatSyncBlockedReason,
      }
    : wsStatus

  useCombatReconnectRefresh({
    room,
    combat,
    wsConnected,
    loadCombat: flow.loadCombat,
    refreshRoom,
  })

  const guardCombatAction = (fn) => (...args) => {
    if (combatSyncBlocked) {
      setError(combatSyncBlockedReason)
      return undefined
    }
    return fn?.(...args)
  }

  return {
    session,
    setSession,
    playerClass,
    playerSubclass,
    playerLevel,
    turnState,
    combat,
    combatOver,
    isProcessing,
    spellModalOpen,
    spellQuickPick,
    playerSpellSlots,
    playerCantrips,
    smitePrompt,
    maneuverModalOpen,
    playerSubclassEffects,
    classResources,
    useLuckyAttack,
    setUseLuckyAttack,
    useBardicAttack,
    setUseBardicAttack,
    useBardicDeathSave,
    setUseBardicDeathSave,
    useBardicEndSave,
    setUseBardicEndSave,
    useBardicSpellSave,
    setUseBardicSpellSave,
    reactionPrompt,
    cuttingWordsConfirm,
    legendaryActionPrompt,
    lairActionPrompt,
    prediction,
    logs,
    logsEndRef,
    derived,
    wsConnected,
    wsStatus: visibleWsStatus,
    combatSyncBlocked,
    combatSyncBlockedReason,
    canDriveAiTurns,
    loadSessionSnapshot: flow.loadSessionSnapshot,
    actions: {
      onSkillClick: guardCombatAction(onSkillClick),
      handleMoveTo: guardCombatAction(handleMoveTo),
      handleHelpTarget: guardCombatAction(handleHelpTarget),
      handleInspectTarget: guardCombatAction(handleInspectTarget),
      handleSpellHover,
      confirmCuttingWordsCheck: guardCombatAction(confirmCuttingWordsCheck),
      cancelCuttingWordsCheck,
      handleEndTurn: guardCombatAction(flow.handleEndTurn),
      handleDelayTurn: guardCombatAction(flow.handleDelayTurn),
      handleCastSpell: guardCombatAction(flow.handleCastSpell),
      handleEndConcentration: guardCombatAction(flow.handleEndConcentration),
      handleDeathSave: guardCombatAction(flow.handleDeathSave),
      handleSmite: guardCombatAction(flow.handleSmite),
      handleReaction: guardCombatAction(flow.handleReaction),
      handleCancelReaction: guardCombatAction(flow.handleCancelReaction),
      handleLegendaryAction: guardCombatAction(flow.handleLegendaryAction),
      handleSkipLegendaryAction: guardCombatAction(flow.handleSkipLegendaryAction),
      handleLairAction: guardCombatAction(flow.handleLairAction),
      handleSkipLairAction: guardCombatAction(flow.handleSkipLairAction),
      handleManeuver: guardCombatAction(flow.handleManeuver),
      setSelectedTarget,
      setAoeHover,
      setAoeLockedCenter,
      setSmitePrompt,
      setSpellModalOpen,
      setSpellQuickPick,
      setManeuverModalOpen,
      setReactionPrompt,
      setLegendaryActionPrompt,
      setLairActionPrompt,
      clearAoePreview,
    },
  }
}
