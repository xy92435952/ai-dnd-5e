import { useCallback, useRef } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates, getCombatTurnToken } from '../utils/combat'
import { getBardicInspiration } from '../utils/bardicInspiration'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

export function useCombatDeathSave({
  sessionId,
  combat,
  setTurnState,
  loadCombatSnapshot,
  playerId,
  isProcessing,
  canActThisTurn = true,
  processingRef,
  setIsProcessing,
  setError,
  setCombat,
  setSession,
  showDice,
  addLog,
  classResources = {},
  useBardicDeathSave = false,
  setUseBardicDeathSave = null,
  setClassResources = null,
}) {
  const key = `death-save:${sessionId}:${combat?.combat_id}:${getCombatTurnToken(combat)}:${playerId}`
  const requestRef = useRef(null)
  const activeKey = useRef(key)
  activeKey.current = key
  return useCallback(async () => {
    if (!playerId || !combat?.combat_id || !canActThisTurn || isProcessing || processingRef.current) return

    processingRef.current = true
    setIsProcessing(true)
    setError('')
    try {
      let intent = requestRef.current?.key === key ? requestRef.current.intent : null
      if (!intent) {
        try { intent = JSON.parse(sessionStorage.getItem(key)) } catch { /* storage optional */ }
      }
      if (!intent) {
        const enabled = Boolean(useBardicDeathSave && getBardicInspiration(classResources))
        intent = { character_id: playerId, combat_id: combat.combat_id,
          expected_turn_token: getCombatTurnToken(combat), use_bardic_inspiration: enabled }
        if (useBardicDeathSave && !enabled) setUseBardicDeathSave?.(false)
      }
      requestRef.current = { key, intent }
      try { sessionStorage.setItem(key, JSON.stringify(intent)) } catch { /* storage optional */ }
      const result = await gameApi.deathSave(sessionId, intent)
      try { sessionStorage.removeItem(key) } catch { /* storage optional */ }
      requestRef.current = null
      if (activeKey.current !== key) return
      showDice({ source: 'server', faces: 20, result: result.d20, rolls: [result.d20], label: '死亡豁免' })
      if (result.bardic_inspiration?.spent) {
        const bardic = result.bardic_inspiration
        showDice({ source: 'server', faces: Number(bardic.die.slice(1)), result: bardic.roll,
          rolls: [bardic.roll], label: `Bardic Inspiration ${bardic.die}`, count: 1 })
      }
      if (result.turn_state) setTurnState?.(result.turn_state)
      if (result.bardic_inspiration?.spent) {
        if (typeof setClassResources === 'function') {
          setClassResources(prev => ({
            ...(prev || {}),
            ...(result.class_resources || {}),
            bardic_inspiration: {
              ...((prev || {}).bardic_inspiration || {}),
              ...((result.class_resources || {}).bardic_inspiration || {}),
              uses_remaining: result.bardic_inspiration.uses_remaining,
            },
          }))
        }
        if (typeof setUseBardicDeathSave === 'function') setUseBardicDeathSave(false)
      }
      setCombat(prev => applyActionResultEntityStates(prev, result))
      setSession?.(prev => {
        if (!prev?.player || prev.player.id !== playerId) return prev
        const targetState = result.target_state || {}
        const nextDeathSaves = Object.prototype.hasOwnProperty.call(targetState, 'death_saves')
          ? targetState.death_saves
          : Object.prototype.hasOwnProperty.call(result, 'death_saves')
            ? result.death_saves
            : prev.player.death_saves
        return {
          ...prev,
          player: {
            ...prev.player,
            hp_current: targetState.hp_current ?? result.hp_current ?? prev.player.hp_current,
            death_saves: nextDeathSaves,
            conditions: targetState.conditions ?? prev.player.conditions,
            class_resources: targetState.class_resources ?? result.class_resources ?? prev.player.class_resources,
            life_state: targetState.life_state ?? result.life_state ?? prev.player.life_state,
          },
        }
      })

      const saves = result.death_saves || result.target_state?.death_saves || {}
      const saveOutcome = result.death_save?.outcome || result.outcome
      const label = result.pending_save ? result.narration : saveOutcome === 'revive'
        ? `${result.character_name || '角色'} 掷出自然 20，恢复 1 HP！`
        : saveOutcome === 'stable'
          ? `${result.character_name || '角色'} 死亡豁免成功并稳定下来。`
          : saveOutcome === 'dead'
            ? `${result.character_name || '角色'} 死亡豁免失败，生命消逝。`
            : `${result.character_name || '角色'} 死亡豁免 d20=${result.d20}（成功 ${saves.successes || 0}/3，失败 ${saves.failures || 0}/3）`
      addLog({
        role: 'system',
        content: label,
        log_type: 'dice',
        dice_result: {
          type: 'death_save',
          d20: result.d20,
          outcome: saveOutcome,
          ...(result.total != null ? { total: result.total } : {}),
          ...(result.bardic_inspiration ? { bardic_inspiration: result.bardic_inspiration } : {}),
        },
        state_changes: buildCombatStateChangeSummary(result, {
          targetName: result.character_name || '角色',
        }),
      })
    } catch (e) {
      const status = e.response?.status ?? e.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) {
        try { sessionStorage.removeItem(key) } catch { /* storage optional */ }
        requestRef.current = null
      }
      if (activeKey.current === key) setError(formatCombatError(e))
    } finally {
      if (activeKey.current === key) {
        try { await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: false }) }
        catch (error) { setError(formatCombatError(error)) }
      }
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    combat, key, setTurnState, loadCombatSnapshot,
    addLog,
    canActThisTurn,
    classResources,
    isProcessing,
    playerId,
    processingRef,
    sessionId,
    setClassResources,
    setCombat,
    setError,
    setIsProcessing,
    setSession,
    setUseBardicDeathSave,
    showDice,
    useBardicDeathSave,
  ])
}
