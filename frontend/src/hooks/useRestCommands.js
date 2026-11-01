import { useCallback, useEffect, useRef, useState } from 'react'
import { gameApi } from '../api/client'

export const restCommandKey = (sessionId, userId) => `rest-command:v1:${sessionId}:${userId || ''}`

function read(key) {
  try {
    const value = JSON.parse(sessionStorage.getItem(key))
    if (!value || value.version !== 1) return null
    if (value.command && (!['rest', 'hit_die'].includes(value.command.kind)
      || typeof value.command.payload?.request_id !== 'string')) return null
    return value
  } catch { return null }
}

function requestId(sessionId) {
  return `${sessionId}:${globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`}`
}

export function useRestCommands({ sessionId, userId, revision, isLoading, blockedReason,
  setError, setIsLoading, setRestOpen, loadSession, onResult }) {
  const key = restCommandKey(sessionId, userId)
  const [saved, setSaved] = useState(null)
  const entry = saved?.key === key ? saved.value : read(key)
  const busy = useRef(false)
  const active = useRef(key)
  useEffect(() => { active.current = key; return () => { active.current = null } }, [key])
  const remember = useCallback(value => {
    try {
      if (value) sessionStorage.setItem(key, JSON.stringify(value))
      else sessionStorage.removeItem(key)
    } catch { /* Keep the exact original request in memory when storage is unavailable. */ }
    if (active.current === key) setSaved({ key, value })
  }, [key])

  const send = useCallback(async command => {
    if (!command || busy.current || isLoading) return
    busy.current = true
    setError('')
    setIsLoading(true)
    setRestOpen(false)
    let result
    try {
      result = command.kind === 'hit_die'
        ? await gameApi.restHitDie(sessionId, command.restId, command.payload)
        : await gameApi.rest(sessionId, command.restType, command.payload)
      const view = command.kind === 'hit_die'
        ? { kind: 'hit_die', rest_type: 'short', characters: [result] } : result
      // Keep the command until the current character snapshot is confirmed too.
      remember({ version: 1, command, result: view })
      if (active.current !== key) return
      onResult?.(view, command)
      await loadSession?.({ throwOnError: true })
      remember({ version: 1, command: null, result: view })
      if (active.current === key && command.restType === 'short' && result.status === 'completed') setRestOpen(true)
    } catch (error) {
      if ([400, 403, 404, 409, 410, 422].includes(error.status) && !result) remember(null)
      if (active.current === key) {
        setError(result ? '操作结果已保存，但页面同步未完成。请确认原操作结果。'
          : [400, 403, 404, 409, 410, 422].includes(error.status) ? error.message
            : '连接中断或结果尚未确认。原休息选择已保留，请确认原操作结果。')
        if (!result) {
          try { await loadSession?.({ throwOnError: true }) } catch { /* The saved command remains available. */ }
        }
      }
    } finally {
      busy.current = false
      if (active.current === key) setIsLoading(false)
    }
  }, [isLoading, key, loadSession, onResult, remember, sessionId, setError, setIsLoading, setRestOpen])

  const start = useCallback(async (kind, details, options) => {
    if (isLoading || busy.current) return
    if (entry?.command || blockedReason) {
      setError(entry?.command ? '请先确认上次休息或生命骰操作的结果。' : blockedReason)
      return
    }
    if (!userId || !Number.isInteger(revision)) {
      setError('正在读取队伍状态，请稍后再选择休息。')
      return
    }
    const command = { kind, ...details, payload: JSON.parse(JSON.stringify({
      ...options, request_id: requestId(sessionId), expected_revision: revision,
    })) }
    remember({ version: 1, command, result: null })
    await send(command)
  }, [blockedReason, entry, isLoading, remember, revision, send, sessionId, setError, userId])

  return {
    restCommandPending: entry?.command || null,
    restResult: entry?.result || null,
    dismissRestResult: () => remember(entry?.command ? { ...entry, result: null } : null),
    handleRest: (restType, options = {}) => start('rest', { restType }, options),
    handleRestHitDie: (restId, characterId) => start('hit_die', { restId }, { character_id: characterId }),
    // A saved request bypasses current rest eligibility, but the server always
    // checks current authority, its original fingerprint and revision.
    retryRestCommand: () => send(entry?.command),
  }
}
