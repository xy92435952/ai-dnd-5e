import { useCallback, useState } from 'react'
import { gameApi } from '../api/client'

export function useCombatNavigationActions({
  sessionId,
  navigate,
  isSyncBlocked = () => false,
  onBlocked = null,
}) {
  const [forceEndConfirmOpen, setForceEndConfirmOpen] = useState(false)

  const guardSynchronization = useCallback(() => {
    if (!isSyncBlocked()) return false
    onBlocked?.()
    return true
  }, [isSyncBlocked, onBlocked])

  const returnToAdventure = useCallback(() => {
    navigate(`/adventure/${sessionId}`)
  }, [navigate, sessionId])

  const endCombatAndReturn = useCallback(async () => {
    if (guardSynchronization()) return
    await gameApi.endCombat?.(sessionId)
    navigate(`/adventure/${sessionId}`)
  }, [guardSynchronization, navigate, sessionId])

  const forceEndCombat = useCallback(() => {
    if (guardSynchronization()) return
    setForceEndConfirmOpen(true)
  }, [guardSynchronization])

  const cancelForceEndCombat = useCallback(() => {
    setForceEndConfirmOpen(false)
  }, [])

  const confirmForceEndCombat = useCallback(async () => {
    setForceEndConfirmOpen(false)
    if (guardSynchronization()) return
    await gameApi.endCombat?.(sessionId)
    navigate(`/adventure/${sessionId}`)
  }, [guardSynchronization, navigate, sessionId])

  return {
    returnToAdventure,
    endCombatAndReturn,
    forceEndCombat,
    forceEndConfirmOpen,
    cancelForceEndCombat,
    confirmForceEndCombat,
  }
}
