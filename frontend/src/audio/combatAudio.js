import { gameAudio } from './gameAudio'
import { publishCombatFeedback } from '../utils/combatFeedback'

// Only pass a new, confirmed HTTP result or an accepted revisioned WS event.
// Never call this from snapshot loaders, history rendering or receipt recovery.
export function combatCue(result = {}) {
  if (result.pending_damage || result.action === 'attack_damage_pending') return null
  if (result.action === 'reaction_prompt' || result.action === 'spell_roll') return null
  if (result.reaction_prompt?.resolution_stage === 'before_damage'
      || result.dice_result?.awaiting_reaction === true) return null
  const attack = result.attack_result || result.attack_roll || result.dice_result?.attack || result
  if (result.action === 'attack_roll' && attack.hit !== false) return null
  if (Number(result.heal ?? result.healing ?? result.spell_result?.heal) > 0) return 'heal'
  if (attack.hit === false) return 'miss'
  if (result.is_crit || attack.is_crit) return 'crit'
  if (Number(result.total_damage ?? result.damage) > 0 || attack.hit === true) return 'hit'
  if (result.action === 'spell' || result.spell_name || result.spell_result?.spell_name) return 'spell'
  return null
}

export function playCombatResult(sessionId, result, { recovery = false, eventId, fallback } = {}) {
  if (recovery) return
  const cue = combatCue(result) || fallback
  publishCombatFeedback(sessionId, result, { recovery, eventId, cue })
  if (!cue) return
  const revision = result?.combat_revision
  const id = Number.isInteger(revision) ? `${sessionId}:combat:${revision}` : eventId
  gameAudio.play(cue, { eventId: id })
}
