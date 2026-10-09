import { useCallback, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates, getCombatTurnToken } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

function readChoice(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

export function useCombatSmiteFlow({ sessionId, playerId, combat, smitePrompt,
  isProcessing, processingRef, setIsProcessing, setError, setSmitePrompt,
  setPlayerSpellSlots, setTurnState, setCombat, setCombatOver, loadCombatSnapshot,
  showDice, addLog }) {
  const key = `combat-smite:${sessionId}:${playerId}:${combat?.combat_id}`
  const [retry, setRetry] = useState(null)
  const choice = retry?.key === key ? retry.choice : readChoice(key)
  const activeKey = useRef(key)
  activeKey.current = key
  const handleSmite = useCallback(async (slotLevel = null) => {
    if (isProcessing || processingRef.current || !playerId || !combat?.combat_id) return
    let current = choice
    if (!current) {
      if (!smitePrompt?.pendingSmiteId) return
      current = { prompt: smitePrompt, intent: {
        character_id: playerId, combat_id: combat.combat_id,
        expected_turn_token: smitePrompt.turnToken || getCombatTurnToken(combat),
        pending_smite_id: smitePrompt.pendingSmiteId,
        decline: slotLevel == null, slot_level: slotLevel,
      } }
    }
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
      } catch { /* Storage is optional; in-memory recovery still works. */ }
      if (activeKey.current === key) setRetry({ key, choice: value })
    }
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    remember(current)
    try {
      const result = await gameApi.smite(sessionId, current.intent)
      remember(null)
      if (activeKey.current !== key) return
      setSmitePrompt(null)
      if (!result.declined) {
        const rolls = result.damage_roll?.rolls || []
        showDice({ source: 'server', faces: 8, result: result.damage_roll?.total,
          rolls, count: rolls.length, label: '神圣斩击' })
        addLog({ role: 'player', content: result.narration, log_type: 'combat',
          dice_result: result.dice_result,
          state_changes: buildCombatStateChangeSummary(result, { targetName: current.prompt.targetId }) })
      }
      if (result.remaining_slots) setPlayerSpellSlots(result.remaining_slots)
      if (result.turn_state) setTurnState(result.turn_state)
      setCombat(prev => applyActionResultEntityStates(prev, result))
      if (result.combat_over) setCombatOver(result.outcome)
    } catch (error) {
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) remember(null)
      if (activeKey.current === key) setError(formatCombatError(error))
    } finally {
      if (activeKey.current === key) {
        try { await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: false }) }
        catch (error) { setError(formatCombatError(error)) }
      }
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [key, choice, smitePrompt, sessionId, playerId, combat, isProcessing, processingRef,
    setIsProcessing, setError, setSmitePrompt, setPlayerSpellSlots, setTurnState,
    setCombat, setCombatOver, loadCombatSnapshot, showDice, addLog])
  const handleCancelSmite = useCallback(() => handleSmite(null), [handleSmite])
  return { handleSmite, handleCancelSmite, smiteRetryPending: Boolean(choice),
    smiteRecoveryPrompt: choice?.prompt,
    smiteNeedsRecovery: Boolean(choice || smitePrompt?.pendingSmiteId) }
}
