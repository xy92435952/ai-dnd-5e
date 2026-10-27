import { useCallback, useState } from 'react'
import { useCombatReturnCommand } from './useCombatReturnCommand'
import { gameApi } from '../api/client'

export function useCombatNavigationActions({
  sessionId,
  navigate,
  combatId = null,
  loadCombat = null,
  setError = null,
  processingRef = null,
  setIsProcessing = null,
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

  const endCommand = useCombatReturnCommand({ kind: 'end', sessionId, combatId,
    loadCombat, setError, processingRef, setIsProcessing,
    isBlocked: guardSynchronization,
    send: body => gameApi.endCombat(sessionId, body),
    onResult: (result, fresh) => {
      // An old completed receipt must never navigate away from a newer battle.
      if (result.combat_over && (!fresh || !fresh.combat)) navigate(`/adventure/${sessionId}`)
      else if (result.pending_return_placement) setError?.(result.narration)
    },
  })
  const endCombatAndReturn = endCommand.execute

  const forceEndCombat = useCallback(() => {
    if (guardSynchronization()) return
    setForceEndConfirmOpen(true)
  }, [guardSynchronization])

  const cancelForceEndCombat = useCallback(() => {
    setForceEndConfirmOpen(false)
  }, [])

  const confirmForceEndCombat = useCallback(async () => {
    setForceEndConfirmOpen(false)
    await endCombatAndReturn()
  }, [endCombatAndReturn])

  return {
    endNeedsRecovery: endCommand.needsRecovery,
    endWaitingPlacement: endCommand.waitingPlacement,
    returnToAdventure,
    endCombatAndReturn,
    forceEndCombat,
    forceEndConfirmOpen,
    cancelForceEndCombat,
    confirmForceEndCombat,
  }
}
