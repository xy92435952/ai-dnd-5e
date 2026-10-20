import { useEffect, useState } from 'react'
import { subscribeCombatFeedback } from '../utils/combatFeedback'

export function useCombatFeedback(sessionId) {
  const [feedback, setFeedback] = useState(null)
  useEffect(() => {
    let timer
    const unsubscribe = subscribeCombatFeedback(event => {
      if (event.sessionId !== sessionId) return
      clearTimeout(timer)
      setFeedback(event)
      timer = setTimeout(() => setFeedback(null), 1400)
    })
    return () => { unsubscribe(); clearTimeout(timer) }
  }, [sessionId])
  return feedback?.sessionId === sessionId ? feedback : null
}
