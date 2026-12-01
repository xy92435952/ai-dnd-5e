import { useCombatAudio } from '../audio/useCombatAudio'
import { useCallback, useRef } from 'react'
import { charactersApi, gameApi } from '../api/client'
import { applyActionResultEntityStates, applyPlayerHpUpdate, getCombatTurnToken } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'
import {
  getInventoryUseSuccessText,
  mergeConsumableUseResult,
  normalizeInventoryItem,
} from '../utils/inventory'

export function useCombatPlayerActions({
  sessionId,
  playerId,
  loadCombatSnapshot,
  combat,
  isProcessing,
  canActThisTurn = true,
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
}) {
  const uncertainFeature = useRef(null)
  const playResult = useCombatAudio(sessionId, session?.is_multiplayer === true)
  const runSimpleAction = useCallback(async (actionText, fallbackNarration) => {
    if (!canActThisTurn || !isPlayerTurn(combat) || isProcessing || processingRef.current) return
    processingRef.current = true
    setIsProcessing(true)
    try {
      const result = await gameApi.combatAction(sessionId, actionText, null, false, false,
        getCombatTurnToken(combat), combat?.id || combat?.combat_id)
      if (result.turn_state) setTurnState(result.turn_state)
      addLog({
        role: 'player',
        content: result.narration || fallbackNarration,
        log_type: 'combat',
        state_changes: buildCombatStateChangeSummary(result),
      })
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    combat,
    canActThisTurn,
    isPlayerTurn,
    isProcessing,
    processingRef,
    sessionId,
    setError,
    setIsProcessing,
    setTurnState,
  ])

  const handleClassFeature = useCallback(async (featureName, params = {}) => {
    if (!canActThisTurn || isProcessing || processingRef.current) return
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    const key = `combat-feature:${sessionId}:${playerId}`
    const intent = JSON.stringify({ featureName, params, turn: getCombatTurnToken(combat) })
    try {
      if (!uncertainFeature.current) {
        try { uncertainFeature.current = JSON.parse(sessionStorage.getItem(key)) } catch { /* Memory retry remains available. */ }
      }
      let command = uncertainFeature.current
      if (command && command.intent !== intent) {
        await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: false })
        if (command.turn === getCombatTurnToken(combat)) throw new Error('上次职业能力结果尚未确认，请再次选择相同能力和参数以核对结果')
        command = null
      }
      command ||= { intent, turn: getCombatTurnToken(combat), payload: {
        ...params, request_id: crypto.randomUUID(), combat_id: combat?.combat_id || combat?.id,
        entity_id: playerId, expected_turn_token: getCombatTurnToken(combat),
      } }
      uncertainFeature.current = command
      try { sessionStorage.setItem(key, JSON.stringify(command)) } catch { /* Memory retry remains available. */ }
      const result = await gameApi.classFeature(sessionId, featureName, command.payload)
      uncertainFeature.current = null
      try { sessionStorage.removeItem(key) } catch { /* Already confirmed. */ }
      // Other legacy feature metadata may be a DC or HP amount, not a die roll.
      if (['second_wind', 'portent'].includes(featureName) && result.dice_roll) {
        showDice({ ...result.dice_roll, source: 'server', count: 1 })
      }
      addLog({
        role: 'player',
        content: result.narration,
        log_type: 'combat',
        state_changes: buildCombatStateChangeSummary(result, { targetName: session?.player?.name || playerId }),
      })
      if (result.turn_state) setTurnState(result.turn_state)
      if (result.class_resources) setClassResources(result.class_resources)
      setCombat(prev => {
        let updated = applyPlayerHpUpdate(prev, playerId, result.hp_current)
        const temporaryHp = result.temporary_hp ?? result.class_resources?.temporary_hp
        if (temporaryHp !== undefined) {
          updated = applyActionResultEntityStates(updated, result.target_state ? result : {
            target_state: {
              target_id: playerId,
              hp_current: result.hp_current,
              temporary_hp: temporaryHp,
              class_resources: result.class_resources,
            },
          })
        } else {
          updated = applyActionResultEntityStates(updated, result)
        }
        return updated
      })
      await loadCombatSnapshot?.({ throwOnError:true, scheduleAi:false })
    } catch (e) {
      if (e.response?.status >= 400 && e.response?.status < 500 && ![408, 429].includes(e.response.status)) {
        uncertainFeature.current = null
        try { sessionStorage.removeItem(key) } catch { /* Rejected by server. */ }
      } else if (uncertainFeature.current && loadCombatSnapshot) {
        // A lost response may have committed a feature and opened a choice for
        // another character. Recover its snapshot without resending the command.
        try {
          await loadCombatSnapshot({ throwOnError: true, scheduleAi: false })
          setError('未收到职业能力回执，已重新读取战斗状态。请先处理页面上的待选结果；若状态仍未更新，可再次选择相同能力核对。')
        } catch {
          setError('暂时无法确认职业能力结果。网络恢复后请刷新页面，原操作已保留，不会在重连时自动再次执行。')
        }
        return
      }
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    combat,
    loadCombatSnapshot,
    canActThisTurn,
    isProcessing,
    playerId,
    processingRef,
    sessionId,
    session?.player?.name,
    setClassResources,
    setCombat,
    setError,
    setIsProcessing,
    setTurnState,
    showDice,
  ])

  const handleHealingPotion = useCallback(async () => {
    if (!canActThisTurn || !isPlayerTurn(combat) || isProcessing || processingRef.current) return
    const player = [session?.player, ...(session?.companions || [])].find(char => char?.id === playerId) || session?.player
    if (!player?.id) {
      setError('找不到当前角色，无法使用治疗药剂')
      return
    }
    const potion = (player.equipment?.gear || [])
      .map((item, index) => normalizeInventoryItem(item, 'gear', index))
      .find(item => item.name === 'Healing Potion' || item.name === 'Greater Healing Potion')
    if (!potion) {
      setError('背包中没有可用的治疗药剂')
      return
    }

    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      const result = await charactersApi.useItem(player.id, potion.name, {
        session_id: sessionId,
        use_in_combat: true,
        combat_id: combat?.combat_id || combat?.id,
        expected_turn_token: getCombatTurnToken(combat),
      })
      playResult(result, { fallback: 'heal' })
      if (loadCombatSnapshot) await loadCombatSnapshot({ throwOnError: true, scheduleAi: true })
      else {
        setSession?.(mergeConsumableUseResult(session, result))
        if (result.turn_state) setTurnState(result.turn_state)
      }
      addLog({
        role: 'player',
        content: getInventoryUseSuccessText(potion, result),
        log_type: 'combat',
        state_changes: buildCombatStateChangeSummary(result, {
          targetName: player.name || player.id,
          hpBefore: player.hp_current,
        }),
      })
    } catch (e) {
      setError(formatCombatError(e))
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    playerId,
    loadCombatSnapshot,
    canActThisTurn,
    combat,
    isPlayerTurn,
    isProcessing,
    processingRef,
    session,
    sessionId,
    playResult,
    setError,
    setIsProcessing,
    setSession,
    setTurnState,
  ])

  return {
    handleClassFeature,
    handleHealingPotion,
    handleDodge: () => runSimpleAction('闪避', '你采取了闪避姿态，专注于躲避攻击。'),
    handleDash: () => runSimpleAction('冲刺', '你使用冲刺，移动力翻倍！'),
    handleDisengage: () => runSimpleAction('脱离接战', '你脱离接战，本回合移动不触发借机攻击。'),
  }
}
