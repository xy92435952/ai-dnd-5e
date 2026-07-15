import { useCallback, useRef } from 'react'
import { useCombatAiTurns } from './useCombatAiTurns'
import { useCombatAttackFlow } from './useCombatAttackFlow'
import { useCombatLoader } from './useCombatLoader'
import { useCombatDeathSave } from './useCombatDeathSave'
import { useCombatPlayerActions } from './useCombatPlayerActions'
import { useCombatSpecialActions } from './useCombatSpecialActions'
import { useCombatSpellFlow } from './useCombatSpellFlow'
import { useCombatTurnControls } from './useCombatTurnControls'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates, getPlayerTurnState, isPlayerCombatTurn } from '../utils/combat'
import { resolveCombatReactionPrompt } from '../utils/combatSession'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

export function useCombatFlowHandlers({
  sessionId,
  showDice,
  page,
  targeting,
  log,
  controlledPlayerId = null,
  canActThisTurn = true,
  canDriveAiTurns = true,
  prediction = null,
  onCombatEnded,
  revisionSync,
  isSyncBlocked = () => false,
  canDriveAiTurnsNow = () => canDriveAiTurns,
}) {
  const {
    combat,
    setCombat,
    isProcessing,
    setIsProcessing,
    setCombatOver,
    setSpellModalOpen,
    playerSpellSlots,
    setPlayerSpellSlots,
    setPlayerKnownSpells,
    setPlayerCantrips,
    playerId,
    setPlayerId,
    setTurnState,
    smitePrompt,
    setSmitePrompt,
    setPlayerClass,
    setPlayerLevel,
    setClassResources,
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
    setPlayerSubclass,
    setPlayerSubclassEffects,
    playerSubclassEffects,
    setReactionPrompt,
    setLegendaryActionPrompt,
    setLairActionPrompt,
    initiativeShown,
    setInitiativeShown,
    session,
    setSession,
    aiTimer,
    processingRef,
    setError,
  } = page
  const {
    selectedTarget,
    setSelectedTarget,
    aoeLockedCenter,
    setMoveMode,
    isRanged,
    selectedWeaponName,
    setHelpMode,
  } = targeting
  const { setLogs, addLog } = log
  const actorId = controlledPlayerId || playerId
  const loadCombatRef = useRef(null)
  const loadCombatSnapshot = useCallback(
    options => loadCombatRef.current?.(options),
    [],
  )

  const isPlayerTurn = useCallback((combatState) => isPlayerCombatTurn(combatState), [])

  const { triggerAiTurn } = useCombatAiTurns({
    sessionId,
    playerId: actorId,
    processingRef,
    setIsProcessing,
    setCombat,
    setTurnState,
    setReactionPrompt,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    setCombatOver,
    addLog,
    showDice,
    loadCombatSnapshot,
    isSyncBlocked,
    canDriveAiTurnsNow,
  })

  const continueAfterLegendaryWindow = useCallback((combatState = combat) => {
    const nextEntry = combatState?.turn_order?.[combatState.current_turn_index]
    if (canDriveAiTurnsNow() && !isSyncBlocked() && nextEntry && !nextEntry.is_player) {
      aiTimer.current = setTimeout(() => {
        aiTimer.current = null
        if (!isSyncBlocked() && canDriveAiTurnsNow()) triggerAiTurn()
      }, 600)
    } else if (nextEntry?.is_player) {
      setTurnState(getPlayerTurnState(combatState, nextEntry.character_id))
    }
  }, [aiTimer, canDriveAiTurnsNow, combat, isSyncBlocked, setTurnState, triggerAiTurn])

  const restoreReactionPromptFromSnapshot = useCallback((combatSnapshot) => {
    const playerTurnState = combatSnapshot && actorId ? getPlayerTurnState(combatSnapshot, actorId) : null
    const reactionPrompt = resolveCombatReactionPrompt({
      turnState: playerTurnState,
      playerId: actorId,
      reactionPrompt: combatSnapshot?.reaction_prompt,
      playerCanReact: combatSnapshot?.player_can_react,
    })
    if (!reactionPrompt) return false
    if (actorId) setTurnState(playerTurnState)
    setReactionPrompt(reactionPrompt)
    return true
  }, [actorId, setReactionPrompt, setTurnState])

  const { loadCombat, loadSessionSnapshot } = useCombatLoader({
    sessionId,
    initiativeShown,
    aiTimer,
    setCombat,
    setSession,
    setPlayerId,
    setPlayerSpellSlots,
    setPlayerKnownSpells,
    setPlayerCantrips,
    setPlayerClass,
    setPlayerLevel,
    setClassResources,
    setPlayerSubclass,
    setPlayerSubclassEffects,
    setTurnState,
    setReactionPrompt,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    setLogs,
    setInitiativeShown,
    setError,
    onCombatEnded,
    showDice,
    triggerAiTurn,
    isPlayerTurn,
    canDriveAiTurns,
    revisionSync,
    isSyncBlocked,
    canDriveAiTurnsNow,
  })
  loadCombatRef.current = loadCombat

  const { handleEndTurn, handleDelayTurn } = useCombatTurnControls({
    sessionId,
    combat,
    isProcessing,
    canActThisTurn,
    isPlayerTurn,
    processingRef,
    aiTimer,
    setIsProcessing,
    setMoveMode,
    setHelpMode,
    setError,
    setCombat,
    setTurnState,
    setCombatOver,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    showDice,
    addLog,
    triggerAiTurn,
    canDriveAiTurns,
    classResources,
    useBardicEndSave,
    setUseBardicEndSave,
    setClassResources,
    loadCombat,
    isSyncBlocked,
    canDriveAiTurnsNow,
  })

  const handleAttack = useCombatAttackFlow({
    sessionId,
    playerId: actorId,
    selectedTarget,
    isRanged,
    selectedWeaponName,
    combat,
    isProcessing,
    canActThisTurn,
    isPlayerTurn,
    processingRef,
    setIsProcessing,
    setError,
    showDice,
    addLog,
    setTurnState,
    setCombat,
    setSelectedTarget,
    setSmitePrompt,
    setCombatOver,
    prediction,
    classResources,
    useLuckyAttack,
    setUseLuckyAttack,
    useBardicAttack,
    setUseBardicAttack,
    setClassResources,
  })

  const handleCastSpell = useCombatSpellFlow({
    sessionId,
    playerId: actorId,
    selectedTarget,
    aoeHover: aoeLockedCenter || targeting.aoeHover,
    isProcessing,
    canActThisTurn,
    processingRef,
    setIsProcessing,
    setSpellModalOpen,
    setError,
    setTurnState,
    setCombat,
    setPlayerSpellSlots,
    playerSpellSlots,
    setClassResources,
    addLog,
    setSelectedTarget,
    setCombatOver,
    showDice,
    combat,
    prediction,
    useBardicSpellSave,
    setUseBardicSpellSave,
  })

  const handleEndConcentration = useCallback(async () => {
    if (!actorId || isProcessing || processingRef.current) return
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      const result = await gameApi.endConcentration(sessionId, actorId)
      setCombat(prev => applyActionResultEntityStates(prev, result))
      addLog({
        role: 'player',
        content: result.narration || '结束专注',
        log_type: 'combat',
        dice_result: result,
        state_changes: buildCombatStateChangeSummary(result),
      })
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    actorId,
    addLog,
    isProcessing,
    processingRef,
    sessionId,
    setCombat,
    setError,
    setIsProcessing,
  ])

  const handleLegendaryAction = useCallback(async (legendaryActorId, actionId = null, targetId = null) => {
    if (!legendaryActorId || isProcessing || processingRef.current) return
    setLegendaryActionPrompt(null)
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      const result = await gameApi.useLegendaryAction(sessionId, legendaryActorId, actionId, targetId)
      addLog({
        role: 'system',
        content: result.narration || result.log_msg || '传奇动作',
        log_type: 'combat',
        dice_result: result.dice_result || result.legendary_action || null,
        state_changes: buildCombatStateChangeSummary(result),
      })
      setCombat(prev => applyActionResultEntityStates(prev, result))
      const refreshed = await loadCombat({ throwOnError: true, scheduleAi: false })
      const fresh = refreshed?.combat || null
      if (restoreReactionPromptFromSnapshot(fresh)) return
      if (fresh) {
        continueAfterLegendaryWindow(fresh)
      } else {
        continueAfterLegendaryWindow()
      }
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    continueAfterLegendaryWindow,
    isProcessing,
    loadCombat,
    processingRef,
    restoreReactionPromptFromSnapshot,
    sessionId,
    setCombat,
    setError,
    setIsProcessing,
    setLegendaryActionPrompt,
  ])

  const handleSkipLegendaryAction = useCallback(async () => {
    if (isProcessing || processingRef.current) return
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      await gameApi.skipLegendaryAction(sessionId)
      setLegendaryActionPrompt(null)
      const refreshed = await loadCombat({ throwOnError: true, scheduleAi: false })
      continueAfterLegendaryWindow(refreshed?.combat || combat)
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    continueAfterLegendaryWindow,
    isProcessing,
    loadCombat,
    processingRef,
    combat,
    sessionId,
    setError,
    setIsProcessing,
    setLegendaryActionPrompt,
  ])

  const handleLairAction = useCallback(async (sourceId, actionId = null, targetId = null) => {
    if (isProcessing || processingRef.current) return
    setLairActionPrompt(null)
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      const result = await gameApi.useLairAction(sessionId, sourceId, actionId, targetId)
      addLog({
        role: 'system',
        content: result.narration || result.log_msg || '巢穴动作',
        log_type: 'combat',
        dice_result: result.dice_result || result.lair_action || null,
        state_changes: buildCombatStateChangeSummary(result),
      })
      setCombat(prev => applyActionResultEntityStates(prev, result))
      const refreshed = await loadCombat({ throwOnError: true, scheduleAi: false })
      const fresh = refreshed?.combat || null
      if (restoreReactionPromptFromSnapshot(fresh)) return
      if (fresh) {
        continueAfterLegendaryWindow(fresh)
      } else {
        continueAfterLegendaryWindow()
      }
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    continueAfterLegendaryWindow,
    isProcessing,
    loadCombat,
    processingRef,
    restoreReactionPromptFromSnapshot,
    sessionId,
    setCombat,
    setError,
    setIsProcessing,
    setLairActionPrompt,
  ])

  const handleSkipLairAction = useCallback(async () => {
    if (isProcessing || processingRef.current) return
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      await gameApi.skipLairAction(sessionId)
      setLairActionPrompt(null)
      const refreshed = await loadCombat({ throwOnError: true, scheduleAi: false })
      continueAfterLegendaryWindow(refreshed?.combat || combat)
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    continueAfterLegendaryWindow,
    isProcessing,
    loadCombat,
    processingRef,
    combat,
    sessionId,
    setError,
    setIsProcessing,
    setLairActionPrompt,
  ])

  const handleDeathSave = useCombatDeathSave({
    sessionId,
    playerId: actorId,
    isProcessing,
    canActThisTurn,
    processingRef,
    setIsProcessing,
    setError,
    setCombat,
    setSession,
    showDice,
    addLog,
    classResources,
    useBardicDeathSave,
    setUseBardicDeathSave,
    setClassResources,
  })

  const {
    handleClassFeature,
    handleHealingPotion,
    handleDodge,
    handleDash,
    handleDisengage,
  } = useCombatPlayerActions({
    sessionId,
    playerId: actorId,
    combat,
    isProcessing,
    canActThisTurn,
    isPlayerTurn,
    processingRef,
    setIsProcessing,
    setError,
    setTurnState,
    setClassResources,
    setCombat,
    session,
    setSession,
    showDice,
    addLog,
  })

  const {
    handleSmite,
    handleReaction,
    handleCancelReaction,
    handleManeuver,
  } = useCombatSpecialActions({
    sessionId,
    selectedTarget,
    isProcessing,
    canActThisTurn,
    smitePrompt,
    playerSubclassEffects,
    processingRef,
    setIsProcessing,
    setError,
    setSmitePrompt,
    setPlayerSpellSlots,
    setTurnState,
    setClassResources,
    setCombat,
    setReactionPrompt,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    setCombatOver,
    triggerAiTurn,
    loadCombatSnapshot: loadCombat,
    showDice,
    addLog,
  })

  return {
    isPlayerTurn,
    loadCombat,
    loadSessionSnapshot,
    handleEndTurn,
    handleDelayTurn,
    handleAttack,
    handleCastSpell,
    handleEndConcentration,
    handleDeathSave,
    handleClassFeature,
    handleHealingPotion,
    handleDodge,
    handleDash,
    handleDisengage,
    handleSmite,
    handleReaction,
    handleCancelReaction,
    handleLegendaryAction,
    handleSkipLegendaryAction,
    handleLairAction,
    handleSkipLairAction,
    handleManeuver,
  }
}
