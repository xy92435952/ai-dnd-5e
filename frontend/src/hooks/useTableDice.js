import { useCallback, useEffect, useRef, useState } from 'react'
import { useGameStore } from '../store/gameStore'

function mergeCheck(current, next) {
  if (current?.check_id !== next.check_id) return next
  if (current.phase !== 'pending' && next.phase === 'pending') return current
  if (current.help_assist && !next.help_assist && next.phase === 'pending') return current
  const keepReactions = (current.reaction_version || 0) > (next.reaction_version || 0)
  return { ...current, ...next, ...(keepReactions ? {
    reactions: current.reactions, reaction_version: current.reaction_version,
  } : {}) }
}

export function useTableDice(sessionId, userId) {
  const [table, setTable] = useState(null)
  const shown = useRef(new Set())
  const showDice = useGameStore(s => s.showDice)
  const owner = sessionId + '/' + userId
  useEffect(() => () => {
    const store = useGameStore.getState()
    if (store.diceRoll?.tableOwner === owner) store.hideDice()
  }, [owner])
  const receive = useCallback(event => {
    if (!event?.check_id) return
    if (event.type === 'dice_reaction_updated') {
      setTable(prev => prev?.owner === owner && prev.check_id === event.check_id
        && (event.reaction_version == null || event.reaction_version >= prev.reaction_version)
        ? { ...prev, reactions: event.reactions, reaction_version: event.reaction_version ?? prev.reaction_version } : prev)
      return
    }
    const result = event.result || (event.d20 != null ? event : null)
    const isRoll = event.type === 'dice_roll_ceremony'
    const id = owner + '/' + event.check_id
    const fresh = !shown.current.has(id)
    if (isRoll && !fresh) return
    const check = { reaction_version: 0, ...event, owner, result }
    setTable(prev => mergeCheck(prev?.owner === owner ? prev : null, check))
    if (isRoll && result?.d20) {
      shown.current.add(id)
      if (shown.current.size > 64) shown.current.delete(shown.current.values().next().value)
      showDice({
        tableOwner: owner, checkId: event.check_id, faces: 20, result: result.d20, source: 'server',
        count: result.other_roll == null ? 1 : 2, otherRoll: result.other_roll,
        label: `🎲 ${event.actor_name} · ${event.check_type}检定 (DC ${event.dc})`,
        checkType: 'ability', criticalOutcomes: Boolean(result.critical_outcomes),
        helperName: event.help_assist?.helper_character_name,
      })
    }
  }, [owner, showDice])
  const restore = useCallback(snapshot => {
    if (snapshot) receive(snapshot)
    else setTable(prev => prev?.phase === 'pending' ? null : prev)
  }, [receive])
  const dismiss = useCallback(() => setTable(null), [])
  return { ceremony: table?.owner === owner ? table : null, receive, restore, dismiss }
}
