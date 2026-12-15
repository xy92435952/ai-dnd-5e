// Presentation events originate only in confirmed action/live-WS handlers.
// Loaders and receipt recovery never publish; no state changes or requests here.
const listeners = new Set()
const seen = new Set()
let sequence = 0

export function publishCombatFeedback(sessionId, result, { recovery, eventId, cue } = {}) {
  if (recovery || !sessionId || !result) return
  const movement = result.movement || (result.type === 'entity_moved' ? result : null)
  if (!cue && !movement) return
  const key = Number.isInteger(result.combat_revision)
    ? `${sessionId}:${result.combat_revision}` : eventId ? `${sessionId}:${eventId}` : null
  if (key && seen.has(key)) return
  if (key) seen.add(key)
  if (seen.size > 512) seen.delete(seen.values().next().value)
  const kind = cue || 'move'
  const amount = Number(kind === 'heal'
    ? result.heal ?? result.healing ?? result.spell_result?.heal
    : result.total_damage ?? result.damage)
  const text = ({ hit: Number.isFinite(amount) && amount > 0 ? `命中 −${amount}` : '命中',
    crit: Number.isFinite(amount) && amount > 0 ? `暴击 −${amount}` : '暴击',
    miss: '未命中', heal: Number.isFinite(amount) && amount > 0 ? `治疗 +${amount}` : '治疗',
    spell: '法术生效', move: '移动完成', turn: '轮到你了' })[kind]
  if (!text) return
  // A multi-target total belongs to the global cue, never to just the first token.
  // The combat log retains the authoritative damage for each target.
  const targets = Array.isArray(result.target_results) ? result.target_results : []
  const multipleTargets = new Set(targets.map(target => target?.target_id).filter(Boolean)).size > 1
  const event = { id: ++sequence, sessionId, kind, text,
    targetId: multipleTargets ? '' : String(result.target_id || result.target_state?.target_id || result.entity_id || result.actor_id || '') }
  const actorId = result.attacker_id || result.caster_id || result.actor_id
  if (actorId) event.actorId = String(actorId)
  for (const listener of listeners) listener(event)
}

export function subscribeCombatFeedback(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}
