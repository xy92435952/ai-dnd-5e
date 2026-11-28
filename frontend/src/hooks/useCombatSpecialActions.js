import { useCombatReactionFlow } from './useCombatReactionFlow'
import { useCombatSmiteFlow } from './useCombatSmiteFlow'
import { useCombatManeuverFlow } from './useCombatManeuverFlow'

export function useCombatSpecialActions({
  sessionId,
  userId,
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
  currentRevision,
  showDice,
  addLog,
  onAttackManeuverResolved,
  onSpellResolved,
}) {
  const smiteFlow = useCombatSmiteFlow({ sessionId, playerId, combat, smitePrompt,
    isProcessing, processingRef, setIsProcessing, setError, setSmitePrompt,
    setPlayerSpellSlots, setTurnState, setCombat, setCombatOver, loadCombatSnapshot,
    showDice, addLog })

  const reactionFlow = useCombatReactionFlow({ sessionId, userId, playerId, combat, reactionPrompt,
    onAttackManeuverResolved, onSpellResolved,
    isProcessing, processingRef, setIsProcessing, setError, setReactionPrompt,
    setPlayerSpellSlots, setTurnState, setClassResources, setCombat, setCombatOver,
    setLairActionPrompt, setLegendaryActionPrompt, loadCombatSnapshot, currentRevision, showDice, addLog })

  const maneuverFlow = useCombatManeuverFlow({ sessionId, playerId, combat, selectedTarget,
    isProcessing, canActThisTurn, processingRef, setIsProcessing, setError,
    setTurnState, setClassResources, setCombat, loadCombatSnapshot, showDice, addLog })

  return {
    ...smiteFlow,
    ...reactionFlow,
    ...maneuverFlow,
  }
}
