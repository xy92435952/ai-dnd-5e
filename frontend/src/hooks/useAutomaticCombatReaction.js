import { useEffect, useRef, useState } from 'react'

// Only a server-designated choice is automated. It uses the same stored command
// and retry handler as a manual reaction, including the original event identity.
export function useAutomaticCombatReaction({ sessionId, combatId, reactionPrompt,
  choice, handleReaction, isProcessing, processingRef }) {
  const attempted = useRef(new Map())
  const [connection, setConnection] = useState(0)
  useEffect(() => {
    const online = () => setConnection(value => value + 1)
    window.addEventListener('online', online)
    return () => window.removeEventListener('online', online)
  }, [])

  useEffect(() => {
    const prompt = reactionPrompt || (choice?.options?.automaticReaction ? choice.prompt : null)
    const type = prompt?.automatic_reaction
    if (!['riposte', 'decline'].includes(type) || prompt?.trigger !== 'melee_attack_missed'
      || !prompt.pending_reaction_id || !prompt.reactor_character_id
      || isProcessing || processingRef.current || navigator.onLine === false) return
    if (choice && (!choice.options?.automaticReaction
      || choice.options.pendingReactionId !== prompt.pending_reaction_id)) return
    const requested = choice?.type || type
    const key = `${sessionId}:${combatId}:${prompt.pending_reaction_id}:${requested}:${connection}`
    const attempts = attempted.current.get(key) || 0
    const send = () => {
      attempted.current.set(key, attempts + 1)
      if (attempted.current.size > 128) attempted.current.delete(attempted.current.keys().next().value)
      void handleReaction(requested, prompt.target_id || prompt.attacker_id, prompt.reactor_character_id,
        { prompt, automatic_reaction: true })
    }
    if (!attempts) send()
    // A retained command means the response was not confirmed. Retry the same
    // identity twice with backoff, then leave the existing recovery button.
    // Online/remount starts a fresh bounded recovery window.
    else if (choice?.options?.automaticReaction && attempts < 3) {
      const timer = window.setTimeout(send, attempts === 1 ? 1000 : 3000)
      return () => window.clearTimeout(timer)
    }
  }, [sessionId, combatId, reactionPrompt, choice, handleReaction, isProcessing, processingRef, connection])
}
