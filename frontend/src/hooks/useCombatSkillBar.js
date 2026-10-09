import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'

export function useCombatSkillBar({ sessionId, playerId, refreshKey }) {
  const [skillBar, setSkillBar] = useState(null)

  useEffect(() => {
    if (!sessionId || !playerId) return undefined

    let mounted = true
    gameApi.getSkillBar(sessionId, playerId)
      .then((data) => {
        if (mounted && data?.bar) setSkillBar({ sessionId, playerId, bar: data.bar })
      })
      .catch(() => undefined)

    return () => { mounted = false }
  }, [sessionId, playerId, refreshKey])

  return skillBar?.sessionId === sessionId && skillBar?.playerId === playerId ? skillBar.bar : null
}
