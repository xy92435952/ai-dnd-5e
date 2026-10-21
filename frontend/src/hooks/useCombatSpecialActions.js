import { useCombatReactionFlow } from './useCombatReactionFlow'
import { useCombatSmiteFlow } from './useCombatSmiteFlow'
import { useCallback } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

export function useCombatSpecialActions({
  sessionId,
  combat,
  playerId,
  selectedTarget,
  isProcessing,
  canActThisTurn = true,
  smitePrompt,
  reactionPrompt,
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
  loadCombatSnapshot,
  showDice,
  addLog,
  onAttackManeuverResolved,
}) {
  const smiteFlow = useCombatSmiteFlow({ sessionId, playerId, combat, smitePrompt,
    isProcessing, processingRef, setIsProcessing, setError, setSmitePrompt,
    setPlayerSpellSlots, setTurnState, setCombat, setCombatOver, loadCombatSnapshot,
    showDice, addLog })

  const reactionFlow = useCombatReactionFlow({ sessionId, playerId, combat, reactionPrompt,
    onAttackManeuverResolved,
    isProcessing, processingRef, setIsProcessing, setError, setReactionPrompt,
    setPlayerSpellSlots, setTurnState, setClassResources, setCombat, setCombatOver,
    setLairActionPrompt, setLegendaryActionPrompt, loadCombatSnapshot, showDice, addLog })

  const handleManeuver = useCallback(async (maneuverName) => {
    if (!canActThisTurn || isProcessing || !selectedTarget) return
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      const result = await gameApi.maneuver(sessionId, maneuverName, selectedTarget)
      const sdFaces = Number(String(result.superiority_die || '').replace(/^d/, ''))
      if ([6, 8, 10, 12].includes(sdFaces) && Number.isFinite(result.superiority_die_roll)) {
        showDice({ source: 'server', faces: sdFaces, result: result.superiority_die_roll, label: `战技·${maneuverName}` })
      }
      addLog({
        role: 'player',
        content: result.narration || result.description,
        log_type: 'combat',
        dice_result: result.superiority_die_roll ? {
          type: 'maneuver',
          value: result.superiority_die_roll,
          die: result.superiority_die,
        } : null,
        state_changes: buildCombatStateChangeSummary(result, {
          targetName: selectedTarget,
        }),
      })
      if (result.turn_state) setTurnState(result.turn_state)
      if (result.class_resources) setClassResources(result.class_resources)
      setCombat(prev => {
        if (!prev) return prev
        return applyActionResultEntityStates(prev, {
          ...result,
          target_id: result.target_id || selectedTarget,
        })
      })
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    canActThisTurn,
    isProcessing,
    processingRef,
    selectedTarget,
    sessionId,
    setClassResources,
    setCombat,
    setError,
    setIsProcessing,
    setTurnState,
    showDice,
  ])

  return {
    ...smiteFlow,
    ...reactionFlow,
    handleManeuver,
  }
}
