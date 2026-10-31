import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'

export function useCombatSpells(sessionId) {
  const [spells, setSpells] = useState([])

  useEffect(() => {
    let mounted = true
    let inFlight = false
    let loaded = false
    let terminal = false
    let retryTimer
    let attempts = 0
    const load = async () => {
      if (!mounted || inFlight || loaded || terminal) return
      clearTimeout(retryTimer)
      inFlight = true
      try {
        const list = await gameApi.getSpells()
        if (mounted) {
          loaded = true
          setSpells(list || [])
        }
      } catch (error) {
        const status = error?.response?.status
        terminal = Boolean(status && status < 500 && status !== 408 && status !== 429)
        if (mounted && !terminal) {
          retryTimer = setTimeout(load, Math.min(1000 * 2 ** Math.min(attempts++, 4), 15000))
        }
      } finally {
        inFlight = false
      }
    }
    void load()
    window.addEventListener('online', load)
    window.addEventListener('focus', load)

    return () => {
      mounted = false
      clearTimeout(retryTimer)
      window.removeEventListener('online', load)
      window.removeEventListener('focus', load)
    }
  }, [sessionId])

  return spells
}
