import { useCallback, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { getBardicInspiration } from '../utils/bardicInspiration'
import { getCombatTurnToken, getPlayerTurnState } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { formatDelayedTurnLog } from '../utils/turnLogs'
import { appendEndSaveLogs } from '../utils/combatLog'

function hasSpentDelayResources(combat, currentEntry) {
  const actorId = currentEntry?.character_id || currentEntry?.id
  if (!actorId) return false
  const turnState = combat?.turn_states?.[actorId] || {}
  return Boolean(
    turnState.action_used
    || turnState.actions_completed
    || turnState.action_surge_used_this_turn
    || turnState.bonus_action_used
    || Number(turnState.movement_used || 0) > 0
    || Number(turnState.attacks_made || 0) > 0
  )
}

export function useCombatTurnControls({
  sessionId,
  combat,
  isProcessing,
  canActThisTurn = true,
  isPlayerTurn,
  processingRef,
  aiTimer,
  setIsProcessing,
  setMoveMode,
  setHelpMode,
  setError,
  setTurnState,
  setLairActionPrompt = null,
  setLegendaryActionPrompt = null,
  showDice,
  addLog,
  triggerAiTurn,
  canDriveAiTurns = true,
  classResources = {},
  useBardicEndSave = false,
  setUseBardicEndSave = null,
  loadCombat,
  isSyncBlocked = () => false,
  canDriveAiTurnsNow = () => canDriveAiTurns,
}) {
  const key = `combat-turn-command:${sessionId}`
  const [pending, setPending] = useState(null)
  const activeKey = useRef(key)
  activeKey.current = key
  const choice = pending?.key === key ? pending.choice : readTurnChoice(key)

  const handleTurnAdvance = useCallback(async (options = {}) => {
    if (isProcessing || processingRef.current) return
    let command = choice
    if (!command) {
      const delay = typeof options === 'boolean' ? options : Boolean(options.delay)
      const afterEntityId = typeof options === 'object' ? options.afterEntityId || null : null
      const currentEntry = combat?.turn_order?.[combat?.current_turn_index ?? 0]
      const canDelayAiTurn = delay && canDriveAiTurnsNow() && currentEntry && currentEntry.is_player !== true
      if (delay && hasSpentDelayResources(combat, currentEntry)) return
      if (!canDelayAiTurn && (!canActThisTurn || !isPlayerTurn(combat))) return
      const turnToken = getCombatTurnToken(combat)
      if (!combat?.combat_id || !turnToken) {
        setError('回合尚未同步，请刷新战斗状态后再操作。')
        return
      }
      const bardic = getBardicInspiration(classResources)
      command = { delay, afterEntityId, turnToken,
        context: { combatId: combat.combat_id,
          requestId: globalThis.crypto?.randomUUID?.() || `turn-${Date.now()}-${Math.random()}`,
          useBardicInspiration: !delay && Boolean(useBardicEndSave) && Boolean(bardic) },
      }
    }
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
      } catch { /* In-memory recovery is retained if storage is unavailable. */ }
      if (activeKey.current === key) setPending({ key, choice: value })
    }
    processingRef.current = true
    setIsProcessing(true)
    setMoveMode(false)
    setHelpMode(false)
    setError('')
    if (aiTimer.current) { clearTimeout(aiTimer.current); aiTimer.current = null }
    remember(command)
    try {
      const result = command.delay
        ? await gameApi.delayTurn(sessionId, command.turnToken, command.afterEntityId, command.context)
        : await gameApi.endTurn(sessionId, command.turnToken, command.context)
      if (activeKey.current !== key) return
      if (!command.logged) {
        appendEndSaveLogs(addLog, result)
        const bardicEndSave = findBardicConditionEndSave(result.condition_end_saves)
        if (bardicEndSave?.spent) {
          const faces = Number(String(bardicEndSave.die || '').replace(/^d/, ''))
          if ([6, 8, 10, 12].includes(faces) && Number.isFinite(bardicEndSave.roll)) {
            showDice?.({ source: 'server', faces, result: bardicEndSave.roll,
              label: `Bardic Inspiration ${bardicEndSave.die}`, count: 1 })
          }
        }
        if (command.delay && result.turn_order_delayed && result.delayed_turn) {
          addLog({ role: 'system', content: formatDelayedTurnLog(result.delayed_turn),
            log_type: 'combat', dice_result: { type: 'delay_turn', ...result.delayed_turn } })
        }
        result.expired_conditions?.forEach(content => addLog({ role: 'system', content, log_type: 'system' }))
        if (result.turn_start_recovery?.log) {
          addLog({ role: 'system', content: result.turn_start_recovery.log, log_type: 'combat',
            dice_result: { turn_start_recovery: result.turn_start_recovery } })
        }
        if (result.turn_start_hazard_log) {
          addLog({ role: 'system', content: result.turn_start_hazard_log, log_type: 'combat',
            dice_result: result.turn_start_hazard ? {
              damage: result.turn_start_hazard.final_damage ?? result.turn_start_hazard.damage ?? 0,
              hazard: result.turn_start_hazard,
            } : null })
        }
        command = { ...command, logged: true }
        remember(command)
      }
      // Receipts can belong to a past turn or completed combat. Only a fresh
      // snapshot may update turn index, resources, outcome and current windows.
      const refreshed = await loadCombat?.({ throwOnError: true, scheduleAi: false })
      if (!refreshed) throw new Error('尚未确认最新战斗状态，请重试确认回合。')
      if (activeKey.current !== key) return
      remember(null)
      if (command.context.useBardicInspiration) setUseBardicEndSave?.(false)
      const fresh = refreshed.combat
      const lairPrompt = fresh?.lair_action_prompt || null
      const legendaryPrompt = fresh?.legendary_action_prompt || null
      setLairActionPrompt?.(lairPrompt)
      setLegendaryActionPrompt?.(legendaryPrompt)
      if (!fresh) return
      const nextEntry = fresh.turn_order?.[fresh.current_turn_index]
      if (nextEntry?.is_player) setTurnState(getPlayerTurnState(fresh, nextEntry.character_id))
      if (!lairPrompt && !legendaryPrompt && !fresh.reaction_pending
          && canDriveAiTurnsNow() && !isSyncBlocked() && nextEntry && !nextEntry.is_player) {
        aiTimer.current = setTimeout(() => {
          aiTimer.current = null
          if (activeKey.current === key && !isSyncBlocked() && canDriveAiTurnsNow()) triggerAiTurn()
        }, 600)
      }
    } catch (error) {
      if (activeKey.current !== key) return
      const status = error.response?.status ?? error.status
      const rejected = status >= 400 && status < 500 && status !== 408 && status !== 429
      if (rejected) remember(null)
      setError(formatCombatError(error))
      if (rejected) {
        try { await loadCombat?.({ throwOnError: true, scheduleAi: false }) }
        catch (refreshError) { setError(formatCombatError(refreshError)) }
      }
    } finally {
      if (activeKey.current === key) {
        processingRef.current = false
        setIsProcessing(false)
      }
    }
  }, [key, choice, addLog, aiTimer, canDriveAiTurnsNow, classResources, combat,
    canActThisTurn, isPlayerTurn, isProcessing, isSyncBlocked, loadCombat,
    processingRef, sessionId, setError, setHelpMode, setIsProcessing,
    setLairActionPrompt, setLegendaryActionPrompt, setMoveMode, setUseBardicEndSave,
    showDice, setTurnState, triggerAiTurn, useBardicEndSave])

  const handleEndTurn = useCallback(
    () => handleTurnAdvance(false),
    [handleTurnAdvance],
  )
  const handleDelayTurn = useCallback(
    (afterEntityId = null) => handleTurnAdvance({ delay: true, afterEntityId }),
    [handleTurnAdvance],
  )

  return { handleEndTurn, handleDelayTurn, turnNeedsRecovery: Boolean(choice),
    handleRecoverTurn: handleEndTurn }

}

function findBardicConditionEndSave(conditionEndSaves = []) {
  if (!Array.isArray(conditionEndSaves)) return null
  for (const item of conditionEndSaves) {
    const bardic = item?.save?.bardic_inspiration
    if (bardic?.spent) return bardic
  }
  return null
}

function readTurnChoice(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}
