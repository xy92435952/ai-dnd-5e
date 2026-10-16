import { useCallback, useEffect, useRef } from 'react'
import { playCombatResult } from './combatAudio'

export function useCombatAudio(sessionId, isMultiplayer = false) {
  const activeSession = useRef(sessionId)
  useEffect(() => {
    activeSession.current = sessionId
    return () => { activeSession.current = null }
  }, [sessionId])
  return useCallback((result, options) => {
    // Multiplayer uses accepted live WS events; HTTP can arrive before or after it.
    if (!isMultiplayer && activeSession.current === sessionId) playCombatResult(sessionId, result, options)
  }, [sessionId, isMultiplayer])
}
