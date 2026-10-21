import { useCallback, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates, getCombatTurnToken } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

function readIntent(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

export function useCombatManeuverFlow({ sessionId, playerId, combat, selectedTarget,
  isProcessing, canActThisTurn = true, processingRef, setIsProcessing, setError,
  setTurnState, setClassResources, setCombat, loadCombatSnapshot, showDice, addLog }) {
  const key = `combat-maneuver:${sessionId}`
  const [retry, setRetry] = useState(null)
  const command = retry?.key === key ? retry.intent : readIntent(key)
  const context = `${key}:${combat?.combat_id}:${playerId}`
  const activeContext = useRef(context)
  activeContext.current = context
  const handleManeuver = useCallback(async (name, targetOverride) => {
    if (isProcessing || processingRef.current) return
    if (!command && (!canActThisTurn || !playerId || !combat?.combat_id || !name)) return
    if (!command && !(targetOverride || selectedTarget)) {
      setError('请先选择本次战技的目标。')
      return
    }
    const intent = command || { maneuver_name: name, target_id: targetOverride || selectedTarget,
      request_id: crypto.randomUUID(), combat_id: combat.combat_id, character_id: playerId,
      expected_turn_token: getCombatTurnToken(combat) }
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
      } catch { /* In-memory retry remains available. */ }
      setRetry({ key, intent: value })
    }
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    remember(intent)
    try {
      const result = await gameApi.maneuver(sessionId, intent.maneuver_name, intent.target_id, intent)
      remember(null)
      if (activeContext.current !== context) return
      const faces = Number(String(result.superiority_die || '').replace(/^d/, ''))
      if ([6, 8, 10, 12].includes(faces) && Number.isFinite(result.superiority_die_roll)) {
        showDice({ source: 'server', faces, result: result.superiority_die_roll, label: `战技·${intent.maneuver_name}` })
      }
      addLog({ role: 'player', content: result.narration || result.description, log_type: 'combat',
        dice_result: result.dice_result || (result.superiority_die_roll ? {
          type: 'maneuver', value: result.superiority_die_roll, die: result.superiority_die } : null),
        state_changes: buildCombatStateChangeSummary(result, { targetName: result.target_name || intent.target_id }) })
      // A replay may describe an older turn. The paired snapshot below owns current resources.
      if (!command && intent.character_id === playerId) {
        if (result.turn_state) setTurnState(result.turn_state)
        if (result.class_resources) setClassResources(result.class_resources)
        setCombat(prev => !prev || (result.combat_revision || 0) < (prev.combat_revision || 0) ? prev
          : applyActionResultEntityStates(prev, { ...result, target_id: result.target_id || intent.target_id }))
      }
    } catch (error) {
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) remember(null)
      if (activeContext.current === context) setError(formatCombatError(error))
    } finally {
      if (activeContext.current === context) {
        try { await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: false }) }
        catch (error) { setError(formatCombatError(error)) }
      }
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [key, context, command, sessionId, playerId, combat, selectedTarget, isProcessing, canActThisTurn,
    processingRef, setIsProcessing, setError, setTurnState, setClassResources, setCombat, loadCombatSnapshot, showDice, addLog])
  return { handleManeuver, maneuverNeedsRecovery: Boolean(command) }
}
