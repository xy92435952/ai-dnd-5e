import { useEffect, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { formatCombatError } from '../utils/combatErrors'

const fallback = new Map()
function read(key) {
  if (fallback.has(key)) return fallback.get(key)
  try {
    const value = JSON.parse(sessionStorage.getItem(key))
    return value?.request_id && value?.combat_id ? value : null
  } catch { return null }
}

export function useSpellConsentCommand({ sessionId, combatId, userId, loadCombat }) {
  const key = `spell-consent:${userId}:${sessionId}:${combatId}`
  const [state, setState] = useState(null)
  const activeKey = useRef(key)
  activeKey.current = key
  const lifecycle = useRef(0)
  const inFlight = useRef(false)
  useEffect(() => () => { lifecycle.current += 1; inFlight.current = false }, [key])
  const current = state?.key === key ? state : {}
  const pending = read(key)

  async function execute(choice) {
    if (inFlight.current || !combatId || !userId) return
    const saved = read(key)
    // An unresolved decision must be retried with its original identity/body.
    if (saved && choice) return
    const body = saved || (choice && { ...choice, spell_name: 'Stoneskin', combat_id: combatId,
      request_id: globalThis.crypto?.randomUUID?.() || `consent-${Date.now()}-${Math.random()}` })
    if (!body) return
    const generation = lifecycle.current
    const isCurrent = () => activeKey.current === key && lifecycle.current === generation
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
        fallback.delete(key)
      } catch { fallback.set(key, value) }
    }
    remember(body)
    inFlight.current = true
    setState({ key, busy: true, error: '' })
    try {
      await gameApi.spellConsent(sessionId, body)
      if (!isCurrent()) return
      const fresh = await loadCombat({ throwOnError: true, scheduleAi: false })
      if (!fresh) throw new Error('尚未取回最新意愿状态，请确认原操作结果。')
      if (!isCurrent()) return
      remember(null)
      setState({ key, busy: false, error: '' })
    } catch (error) {
      if (!isCurrent()) return
      const status = error.status ?? error.response?.status
      if (status >= 400 && status < 500 && ![408, 429].includes(status)) {
        remember(null)
        // Stale versions and control changes need a fresh view before another choice.
        try { await loadCombat({ throwOnError: true, scheduleAi: false }) } catch { /* manual refresh remains available */ }
      }
      if (isCurrent()) setState({ key, busy: false, error: formatCombatError(error) })
    } finally { if (isCurrent()) inFlight.current = false }
  }
  return { execute, busy: Boolean(current.busy), error: current.error || '', needsRecovery: Boolean(pending) }
}
