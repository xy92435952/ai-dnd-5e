import { useCallback, useEffect, useRef, useState } from 'react'
import { formatCombatError } from '../utils/combatErrors'

const unavailableStorage = new Map()

function read(key) {
  if (unavailableStorage.has(key)) return unavailableStorage.get(key)
  try {
    const value = JSON.parse(sessionStorage.getItem(key))
    return value?.body?.request_id && value.body.combat_id ? value : null
  } catch { return null }
}

export function hasUnconfirmedReturnCommand(sessionId) {
  const end = read(`combat-return-command:end:${sessionId}:party`)
  return Boolean((end && !end.waitingPlacement)
    || read(`combat-return-command:concentration:${sessionId}:party`))
}

export function useCombatReturnCommand({ kind, sessionId, combatId, actorId = null,
  send, loadCombat, onResult, setError, processingRef, setIsProcessing,
  isBlocked = () => false }) {
  // A returned target can become the controlled actor during the fresh snapshot.
  // The pending command still belongs to its original body.character_id.
  const key = `combat-return-command:${kind}:${sessionId}:party`
  const [pending, setPending] = useState(null)
  const activeKey = useRef(key)
  activeKey.current = key
  const busy = useRef(false)
  const lifecycle = useRef(0)
  useEffect(() => () => {
    lifecycle.current += 1
    if (busy.current) {
      busy.current = false
      if (processingRef) processingRef.current = false
      setIsProcessing?.(false)
    }
  }, [key, processingRef, setIsProcessing])
  const choice = pending?.key === key ? pending.choice : read(key)
  const execute = useCallback(async () => {
    if (busy.current || processingRef?.current || isBlocked()) return
    if (!choice && !combatId) {
      setError?.('战斗尚未同步，请刷新后再操作。')
      return
    }
    const command = choice || { body: { request_id: globalThis.crypto?.randomUUID?.()
      || `return-${Date.now()}-${Math.random()}`, combat_id: combatId,
      ...(actorId ? { character_id: actorId } : {}) } }
    const generation = lifecycle.current
    const isCurrent = () => activeKey.current === key && lifecycle.current === generation
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
        unavailableStorage.delete(key)
      } catch {
        // The action guard and AI scheduler must see the same in-memory intent.
        unavailableStorage.set(key, value)
      }
      if (isCurrent()) setPending({ key, choice: value })
    }
    busy.current = true
    if (processingRef) processingRef.current = true
    setIsProcessing?.(true)
    setError?.('')
    remember(command)
    try {
      const result = await send(command.body)
      if (!isCurrent()) return
      const fresh = await loadCombat?.({ throwOnError: true, scheduleAi: false })
      if (loadCombat && !fresh) throw new Error('尚未确认最新战斗状态，请取回原操作结果。')
      if (!isCurrent()) return
      remember(result.pending_return_placement ? { ...command, waitingPlacement: true } : null)
      await onResult?.(result, fresh)
    } catch (error) {
      if (!isCurrent()) return
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && ![408, 429].includes(status)) remember(null)
      setError?.(formatCombatError(error))
    } finally {
      if (isCurrent()) {
        busy.current = false
        if (processingRef) processingRef.current = false
        setIsProcessing?.(false)
      }
    }
  }, [actorId, choice, combatId, isBlocked, key, loadCombat, onResult, processingRef, send, setError, setIsProcessing])
  return { execute, needsRecovery: Boolean(choice), waitingPlacement: Boolean(choice?.waitingPlacement) }
}
