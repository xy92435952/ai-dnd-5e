import { hasUnconfirmedReturnCommand } from './useCombatReturnCommand'
import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react'
import { aiTurnCommands, subscribeAiTurn } from '../api/aiTurnCommands'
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
import { selectCombatCharacter } from '../utils/combatSession'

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
  const controlledCharacterIds = session?.controlled_character_ids
  const controlledPlayerId = Array.isArray(controlledCharacterIds)
    ? playerId : (room && myCharacterId ? myCharacterId : playerId)
  const canDriveAiTurns = canDriveAiCombatTurns({ room, myUserId })
  const aiNeedsRecovery = Boolean(useSyncExternalStore(subscribeAiTurn,
    () => aiTurnCommands.pending(sessionId, myUserId)))
  const aiAuthorityRef = useRef(canDriveAiTurns)
  aiAuthorityRef.current = canDriveAiTurns
  const canDriveAiTurnsNow = useCallback(() => aiAuthorityRef.current
    && !hasUnconfirmedReturnCommand(sessionId)
    && !aiTurnCommands.pending(sessionId, myUserId), [sessionId, myUserId])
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
    // A snapshot can confirm the battlefield is gone before the original
    // command receipt arrives. Keep its recovery control mounted across reload.
    if (!hasUnconfirmedReturnCommand(sessionId) && !aiTurnCommands.pending(sessionId, myUserId)
        && !['victory', 'defeat', 'objective_success', 'objective_failed'].includes(outcome)) {
      navigate?.(`/adventure/${sessionId}`)
    }
  }, [
    aiTimer,
    clearAoePreview,
    navigate,
    processingRef,
    sessionId,
    myUserId,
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
    isRanged,
    selectedWeaponName: targeting.selectedWeaponName,
    revision: combat?.combat_revision ?? session?.combat_revision ?? 0,
  })

  const derived = useCombatDerivedState({
    combat,
    session,
    room,
    myCharacterId,
    playerId: controlledPlayerId,
    selectedTarget,
    showThreat,
    controlledCharacterIds,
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
    userId: myUserId,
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
  const snapshotActorId = selectCombatCharacter(combat, session)?.id
  const promptActorId = reactionPrompt?.reactor_character_id
  useEffect(() => {
    // Realtime combat updates can move initiative or issue a reaction for another
    // owned sheet. An AI response may carry the next prompt before its turn-state
    // snapshot arrives; refresh that owner's resources before showing their choice.
    const ownedPromptChanged = promptActorId && controlledCharacterIds?.includes(promptActorId)
      && promptActorId !== playerId
    if (combat && Array.isArray(controlledCharacterIds) && (snapshotActorId !== playerId || ownedPromptChanged)) {
      void loadCombat({ scheduleAi: false })
    }
  }, [combat, controlledCharacterIds, snapshotActorId, promptActorId, playerId, loadCombat])

  const {
    onWsEvent,
    onSkillClick,
    isReadyMove,
    readyMoveTurnState,
    cancelReadyMove,
    handleMoveTo,
    handleHelpTarget,
    handleInspectTarget,
    handleRecoverCheck,
    handleReadyAttack,
    handleReadySpell,
    checkNeedsRecovery,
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
    processingRef,
    canActThisTurn: derived.canActThisTurn && !flow.attackNeedsRecovery && !flow.spellNeedsRecovery && !flow.smiteNeedsRecovery && !flow.reactionNeedsRecovery && !flow.bossNeedsRecovery && !flow.maneuverNeedsRecovery,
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
    if (aiTurnCommands.pending(sessionId, myUserId)) {
      setError('请先确认上次AI行动，再继续当前战场。')
      return undefined
    }
    if (checkNeedsRecovery && fn === handleRecoverCheck) return fn?.(...args)
    if (flow.concentrationNeedsRecovery && fn === flow.handleEndConcentration) return fn?.(...args)
    if (hasUnconfirmedReturnCommand(sessionId)) {
      setError('请先确认上次结束专注或结束战斗的结果。')
      return
    }
    if (flow.turnNeedsRecovery) {
      // A receipt may predate the current actor's pending work. Reconfirm it
      // before allowing new actions without resolving or replacing that work.
      if (fn === flow.handleRecoverTurn) return fn?.(...args)
      setError('请先重试确认上次结束／延后回合的结果。')
      return
    }
    if (checkNeedsRecovery) {
      setError('请先取回上次移动／准备／救援／检定的结果。')
      return
    }
    if (flow.bossNeedsRecovery && ![flow.handleLegendaryAction, flow.handleSkipLegendaryAction,
      flow.handleLairAction, flow.handleSkipLairAction].includes(fn)) {
      setError('请先重试确认刚才的传奇／巢穴动作。')
      return
    }
    if (flow.maneuverNeedsRecovery) {
      if (fn === flow.handleManeuver) return fn?.(...args)
      setError('请先取回上次战技的结果。')
      return
    }
    if (flow.attackNeedsRecovery && ![flow.handleAttack, flow.handleReaction, flow.handleCancelReaction].includes(fn)) {
      setError('请先继续结算攻击')
      return undefined
    }
    if (flow.spellNeedsRecovery && ![flow.handleCastSpell, flow.handleReaction, flow.handleCancelReaction].includes(fn)) {
      setError('请先继续结算法术')
      return undefined
    }
    if (flow.smiteNeedsRecovery && ![flow.handleSmite, flow.handleCancelSmite].includes(fn)) {
      setError('请先选择使用或放弃本次神圣斩击')
      return undefined
    }
    if (flow.reactionNeedsRecovery && ![flow.handleReaction, flow.handleCancelReaction].includes(fn)) {
      setError('请先完成待处理反应选择')
      return undefined
    }
    return fn?.(...args)
  }

  return {
    session,
    aiNeedsRecovery,
    setSession,
    reloadCombat: loadCombat,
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
    legendaryActionPrompt: canDriveAiTurns && flow.bossRecoveryPrompt
      ? (flow.bossRecoveryKind === 'legendary' ? flow.bossRecoveryPrompt : null) : legendaryActionPrompt,
    lairActionPrompt: canDriveAiTurns && flow.bossRecoveryPrompt
      ? (flow.bossRecoveryKind === 'lair' ? flow.bossRecoveryPrompt : null) : lairActionPrompt,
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
    reactionRecoveryPrompt: flow.reactionRecoveryPrompt,
    reactionRetryPending: flow.reactionRetryPending,
    smiteRecoveryPrompt: flow.smiteRecoveryPrompt,
    smiteRetryPending: flow.smiteRetryPending,
    turnNeedsRecovery: flow.turnNeedsRecovery,
    concentrationNeedsRecovery: flow.concentrationNeedsRecovery,
    checkNeedsRecovery,
    attackNeedsRecovery: flow.attackNeedsRecovery,
    attackWaitingForSave: flow.attackWaitingForSave,
    maneuverNeedsRecovery: flow.maneuverNeedsRecovery,
    spellNeedsRecovery: flow.spellNeedsRecovery,
    spellWaiting: flow.spellWaiting,
    actions: {
      handleRecoverTurn: guardCombatAction(flow.handleRecoverTurn),
      handleRecoverCheck: guardCombatAction(handleRecoverCheck),
      handleReadyAttack: guardCombatAction(handleReadyAttack),
      handleReadySpell: guardCombatAction(handleReadySpell),
      handleAttack: guardCombatAction(flow.handleAttack),
      onSkillClick: guardCombatAction(onSkillClick),
      isReadyMove,
      readyMoveTurnState,
      cancelReadyMove,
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
      handleCancelSmite: guardCombatAction(flow.handleCancelSmite),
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
