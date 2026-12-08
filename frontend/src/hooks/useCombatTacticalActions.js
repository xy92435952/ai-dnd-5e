import { useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { getCombatTurnToken } from '../utils/combat'

function readIntent(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) }
  catch { return null }
}

function saveIntent(key, value) {
  try {
    if (value) sessionStorage.setItem(key, JSON.stringify(value))
    else sessionStorage.removeItem(key)
  } catch { /* The current page can still send the command. */ }
}

export function useCombatTacticalActions({ combat, sessionId, actorId, processingRef, setError,
  setIsProcessing, showDice, addLog, reloadCombat, setCombatOver, setSession }) {
  const key = `combat-tactical:${sessionId}:${actorId}`
  const [saved, setSaved] = useState(null)
  const [parleyResult, setParleyResult] = useState(null)
  const activeKey = useRef(key)
  activeKey.current = key
  const pending = saved?.key === key ? saved.command : readIntent(key)

  const run = async command => {
    if (!command || processingRef.current) return
    processingRef.current = true
    setError('')
    setIsProcessing(true)
    setSaved({ key, command })
    saveIntent(key, command)
    try {
      const send = command.kind === 'prop' ? gameApi.interactProp : gameApi.parley
      const result = await send(sessionId, command.intent)
      saveIntent(key, null)
      if (activeKey.current !== key) return
      setSaved({ key, command: null })
      const dice = result.dice_result
      if (command.kind === 'parley') setParleyResult(result)
      const roll = command.kind === 'parley' ? dice : dice?.check || dice?.attack
      if (Number.isInteger(roll?.d20)) showDice({ source: 'server', faces: 20, result: roll.d20,
        rolls: [roll.d20], count: 1, label: command.kind === 'parley' ? '交涉检定' : '环境物件检定' })
      addLog({ id: result.log_id, role: result.log_role || 'system', log_type: 'combat',
        content: result.narration, dice_result: dice })
      if (result.combat_over) {
        if (result.encounter_result) setSession(prev => prev && { ...prev,
          game_state: { ...prev.game_state, last_encounter_result: result.encounter_result } })
        setCombatOver(result.outcome)
      } else {
        await reloadCombat?.()
      }
    } catch (error) {
      if (activeKey.current !== key) return
      if ([400, 401, 403, 404, 409, 422].includes(error.status)) {
        saveIntent(key, null)
        setSaved({ key, command: null })
      }
      setError(error.message || '暂时无法取回行动结果。')
    } finally {
      processingRef.current = false
      if (activeKey.current === key) setIsProcessing(false)
    }
  }

  const submit = (kind, intent) => {
    if (pending) {
      setError('请先取回上一条环境或交涉行动的结果。')
      return
    }
    if (!combat?.combat_id || !actorId) return
    return run({ kind, intent: { ...intent, entity_id: actorId, request_id: crypto.randomUUID(),
      combat_id: combat.combat_id, expected_turn_token: getCombatTurnToken(combat) } })
  }
  return { submit, recover: () => run(pending), pending, parleyResult }
}
