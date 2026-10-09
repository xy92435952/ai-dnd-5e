import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'

export function useCombatPrediction({
  sessionId,
  playerId,
  selectedTarget,
  isRanged,
  selectedWeaponName = '',
  revision = 0,
  delay = 150,
}) {
  const [response, setResponse] = useState(null)
  const key = JSON.stringify([sessionId, playerId, selectedTarget, isRanged, selectedWeaponName, revision])

  useEffect(() => {
    if (!selectedTarget || !playerId || !sessionId) {
      return undefined
    }

    let active = true
    const timer = setTimeout(() => {
      // This panel previews the weapon attack control, regardless of class.
      gameApi.predict(sessionId, playerId, selectedTarget, 'atk', isRanged, selectedWeaponName || null)
        .then(value => { if (active) setResponse({ key, value }) })
        .catch(() => { if (active) setResponse({ key, value: null }) })
    }, delay)

    return () => { active = false; clearTimeout(timer) }
  }, [selectedTarget, playerId, sessionId, isRanged, selectedWeaponName, revision, key, delay])

  return response?.key === key ? response.value : null
}
