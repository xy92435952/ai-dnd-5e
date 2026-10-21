import { useCallback, useRef } from 'react'
import { useCombatBossFlow } from './useCombatBossFlow'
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
    reactionPrompt,
    legendaryActionPrompt,
    lairActionPrompt,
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
    isMultiplayer: session?.is_multiplayer === true,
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
    if (combatState?.reaction_pending || combatState?.legendary_action_prompt || combatState?.lair_action_prompt) return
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
    setSmitePrompt,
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

  const { handleEndTurn, handleDelayTurn, handleRecoverTurn, turnNeedsRecovery } = useCombatTurnControls({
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

  const { handleAttack, attackNeedsRecovery, attackWaitingForSave, onAttackManeuverResolved } = useCombatAttackFlow({
    setReactionPrompt,
    isMultiplayer: session?.is_multiplayer === true,
    loadCombatSnapshot,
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

  const { handleCastSpell, spellNeedsRecovery, spellWaiting } = useCombatSpellFlow({
    isMultiplayer: session?.is_multiplayer === true,
    loadCombatSnapshot,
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

  const bossFlow = useCombatBossFlow({ sessionId, combat, legendaryActionPrompt, lairActionPrompt,
    isProcessing, processingRef, setIsProcessing, setError, setLegendaryActionPrompt,
    setLairActionPrompt, setCombatOver, loadCombat, restoreReactionPromptFromSnapshot,
    continueAfterLegendaryWindow, canDriveAiTurnsNow, addLog })

  const handleDeathSave = useCombatDeathSave({
    combat, setTurnState, loadCombatSnapshot,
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
    loadCombatSnapshot,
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
    handleCancelSmite,
    smiteRetryPending,
    smiteRecoveryPrompt,
    smiteNeedsRecovery,
    handleReaction,
    handleCancelReaction,
    reactionRetryPending,
    reactionRecoveryPrompt,
    reactionNeedsRecovery,
    handleManeuver: handleStandaloneManeuver,
    maneuverNeedsRecovery,
  } = useCombatSpecialActions({
    onAttackManeuverResolved,
    sessionId,
    combat,
    playerId: actorId,
    selectedTarget,
    isProcessing,
    canActThisTurn,
    smitePrompt,
    reactionPrompt,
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
    loadCombatSnapshot,
    showDice,
    addLog,
  })

  const handleManeuver = useCallback((maneuver, target) => {
    if (!maneuverNeedsRecovery && ['precision', 'lunging'].includes(maneuver)) {
      return handleAttack({ maneuver })
    }
    return handleStandaloneManeuver(maneuver, target)
  }, [handleAttack, handleStandaloneManeuver, maneuverNeedsRecovery])

  return {
    isPlayerTurn,
    loadCombat,
    loadSessionSnapshot,
    handleEndTurn,
    handleDelayTurn,
    handleRecoverTurn,
    turnNeedsRecovery,
    handleAttack,
    attackNeedsRecovery,
    attackWaitingForSave,
    spellNeedsRecovery,
    spellWaiting,
    handleCastSpell,
    handleEndConcentration,
    handleDeathSave,
    handleClassFeature,
    handleHealingPotion,
    handleDodge,
    handleDash,
    handleDisengage,
    handleSmite,
    handleCancelSmite,
    smiteRetryPending,
    smiteRecoveryPrompt,
    smiteNeedsRecovery,
    handleReaction,
    handleCancelReaction,
    reactionRetryPending,
    reactionRecoveryPrompt,
    reactionNeedsRecovery,
    ...bossFlow,
    handleManeuver,
    maneuverNeedsRecovery,
  }
}
