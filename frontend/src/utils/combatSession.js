import { getPlayerTurnState } from './combat'
import { isCounterspellCheck, resolveReactionPromptTargetId } from './combatReactionPrompt'

export function selectCombatCharacter(combat, session) {
  const party = [session?.player, ...(session?.companions || [])].filter(Boolean)
  // Old snapshots expose only the primary sheet; an explicit empty list grants no control.
  const ids = session?.controlled_character_ids ?? [session?.player?.id].filter(Boolean)
  const currentId = combat?.turn_order?.[combat.current_turn_index ?? 0]?.character_id
  const reactionId = ids.find(id => getPendingReactionPrompt(getPlayerTurnState(combat, id), id))
  const attackId = ids.find(id => {
    const pending = getPlayerTurnState(combat, id)?.pending_attack
    // A paid hit can wait on another controlled character's defense/save.
    // Select that decision owner before returning to the attack receipt.
    return pending?.hit && !pending.pending_save && !pending.pending_pushing
  })
  const spellId = ids.find(id => getPlayerTurnState(combat, id)?.pending_spell)
  const smiteId = ids.find(id => getPlayerTurnState(combat, id)?.pending_smite && !getPlayerTurnState(combat, id).pending_smite.used)
  const id = attackId || reactionId || smiteId || spellId
    || (ids.includes(currentId) ? currentId : null)
    || (ids.includes(session?.player?.id) ? session.player.id : ids[0])
  return party.find(character => character.id === id) || null
}

export function applyCombatSessionSnapshot({
  combatData,
  sessionData,
  setCombat,
  setSession,
  setPlayerId,
  setPlayerSpellSlots,
  setPlayerKnownSpells,
  setPlayerCantrips,
  setPlayerClass,
  setPlayerLevel,
  setClassResources,
  setPlayerSubclass,
  setPlayerSubclassEffects,
  setTurnState,
  setReactionPrompt,
  setSmitePrompt,
  setLairActionPrompt,
  setLegendaryActionPrompt,
  setLogs,
}) {
  setCombat(combatData)
  setSession(sessionData)

  const player = selectCombatCharacter(combatData, sessionData)
  const playerId = player?.id
  setPlayerId(playerId)

  setPlayerSpellSlots(player?.spell_slots || {})
  setPlayerKnownSpells(player?.known_spells || [])
  setPlayerCantrips(player?.cantrips || [])
  setPlayerClass(player?.char_class || '')
  setPlayerLevel(player?.level || 1)
  setClassResources(player?.class_resources || {})
  setPlayerSubclass(player?.subclass || '')
  setPlayerSubclassEffects(player?.derived?.subclass_effects || {})

  let pendingReaction = null
  const playerTurnState = getPlayerTurnState(combatData, playerId)
  setTurnState(playerTurnState)
  const smite = playerTurnState?.pending_smite
  setSmitePrompt?.(smite && !smite.used && !combatData?.reaction_pending ? {
    show: true, targetId: smite.target_id, isCrit: Boolean(smite.is_crit),
    pendingSmiteId: smite.pending_smite_id, turnToken: smite.turn_token,
    targetIsUndeadOrFiend: Boolean(smite.target_is_undead_or_fiend),
  } : null)
  if (playerId) {
    pendingReaction = resolveCombatReactionPrompt({
      turnState: playerTurnState,
      playerId,
    })
  }
  if (setReactionPrompt) setReactionPrompt(pendingReaction)

  const lairActionPrompt = combatData?.lair_action_prompt || null
  const legendaryActionPrompt = lairActionPrompt
    ? null
    : (combatData?.legendary_action_prompt || null)
  if (setLairActionPrompt) setLairActionPrompt(lairActionPrompt)
  if (setLegendaryActionPrompt) setLegendaryActionPrompt(legendaryActionPrompt)

  const combatLogs = filterCombatSessionLogs(sessionData?.logs)
  setLogs(prevLogs => mergeCombatSessionLogs(combatLogs, prevLogs))

  return {
    playerId,
    playerEntry: (combatData?.turn_order || []).find(t => t.character_id === playerId),
    pendingReaction,
    lairActionPrompt,
    legendaryActionPrompt,
  }
}

export function filterCombatSessionLogs(logs = []) {
  return (logs || []).filter(l =>
    l.log_type === 'combat' || l.log_type === 'system'
  )
}

export function mergeCombatSessionLogs(snapshotLogs = [], localLogs = []) {
  const before = snapshotLogs.map(() => [])
  const pending = []
  const snapshotPositions = new Map()
  snapshotLogs.forEach((log, index) => getCombatLogKeys(log).forEach(key => {
    if (!snapshotPositions.has(key)) snapshotPositions.set(key, index)
  }))
  const seen = new Set(snapshotLogs.flatMap(getCombatLogKeys))

  for (const log of localLogs || []) {
    const keys = getCombatLogKeys(log)
    const position = keys.map(key => snapshotPositions.get(key)).find(index => index !== undefined)
    if (position !== undefined) {
      // A newly persisted action anchors earlier local-only feedback in place.
      // Appending that feedback after the whole snapshot makes an old action
      // look newest. Use known log order, never locale-dependent timestamps.
      before[position].push(...pending.splice(0))
      continue
    }
    if (keys.some(key => seen.has(key))) continue
    if (isLocalCombatLog(log)) {
      pending.push(log)
      keys.forEach(key => seen.add(key))
    }
  }

  return snapshotLogs.flatMap((log, index) => [...before[index], log]).concat(pending)
}

function isLocalCombatLog(log = {}) {
  if (!log || typeof log !== 'object') return false
  if (log.log_type !== 'combat' && log.log_type !== 'system') return false
  return Boolean(log._awaitingSnapshot) || (typeof log.id === 'string' && log.id.startsWith('log-'))
}

function getCombatLogKeys(log = {}) {
  if (!log || typeof log !== 'object') return []
  const keys = []
  if (log.id || log.log_id) keys.push(`id:${log.id || log.log_id}`)
  // An identified command/WS record must not erase another action which
  // happened to produce identical text. Legacy anonymous logs keep their fallback.
  if (log._awaitingSnapshot && keys.length) return keys
  const role = log.role || ''
  const logType = log.log_type || ''
  const content = log.content || ''
  keys.push(['content', role, logType, content].join('|'))
  if (log.dice_result) {
    keys.push(['dice', role, logType, content, JSON.stringify(log.dice_result)].join('|'))
  }
  if (log.reaction_effect) {
    keys.push(['reaction', role, logType, content, JSON.stringify(log.reaction_effect)].join('|'))
  }
  if (log.state_changes) {
    keys.push(['state', role, logType, content, JSON.stringify(log.state_changes)].join('|'))
  }
  return keys
}

export function getPendingReactionPrompt(turnState, playerId) {
  if (!turnState || !playerId) return null
  if (turnState.pending_weapon_dice) return { ...turnState.pending_weapon_dice,
    reactor_character_id: turnState.pending_weapon_dice.reactor_character_id || playerId }
  if (turnState.pending_temporary_hp_choice) return { ...turnState.pending_temporary_hp_choice,
    reactor_character_id: turnState.pending_temporary_hp_choice.reactor_character_id || playerId }
  if (turnState.pending_rally_choice) return { ...turnState.pending_rally_choice,
    reactor_character_id: turnState.pending_rally_choice.reactor_character_id || playerId }
  if (turnState.pending_movement_maneuver) return {
    ...turnState.pending_movement_maneuver,
    reactor_character_id: turnState.pending_movement_maneuver.reactor_character_id || playerId,
  }
  if (turnState.pending_opportunity_trigger) return {
    ...turnState.pending_opportunity_trigger,
    reactor_character_id: turnState.pending_opportunity_trigger.reactor_character_id || playerId,
  }
  if (turnState.pending_ready_trigger) return {
    ...turnState.pending_ready_trigger,
    reactor_character_id: turnState.pending_ready_trigger.reactor_character_id || playerId,
  }
  if (turnState.pending_protection) return {
    ...turnState.pending_protection,
    reactor_character_id: turnState.pending_protection.reactor_character_id || playerId,
  }
  if (turnState.pending_commanders_attack) return {
    ...turnState.pending_commanders_attack,
    reactor_character_id: turnState.pending_commanders_attack.reactor_character_id || playerId,
  }
  if (turnState.pending_attack?.maneuver_prompt) return {
    ...turnState.pending_attack.maneuver_prompt,
    reactor_character_id: turnState.pending_attack.maneuver_prompt.reactor_character_id || playerId,
  }

  if (turnState.pending_maneuver_move) return {
    ...turnState.pending_maneuver_move,
    reactor_character_id: turnState.pending_maneuver_move.reactor_character_id || playerId,
  }

  if (turnState.pending_indomitable) return {
    ...turnState.pending_indomitable,
    reactor_character_id: turnState.pending_indomitable.reactor_character_id || playerId,
  }
  if (turnState.pending_reaction_save) return {
    ...turnState.pending_reaction_save,
    reactor_character_id: turnState.pending_reaction_save.reactor_character_id || playerId,
  }
  if (turnState.pending_maneuver_save) return {
    ...turnState.pending_maneuver_save,
    reactor_character_id: turnState.pending_maneuver_save.reactor_character_id || playerId,
  }

  const bardicSpellSaveReaction = turnState.pending_bardic_spell_save_reaction
  if (
    bardicSpellSaveReaction?.trigger === 'spell_save'
    || bardicSpellSaveReaction?.trigger === 'bardic_spell_save'
  ) {
    return {
      ...bardicSpellSaveReaction,
      reactor_character_id: bardicSpellSaveReaction.reactor_character_id || playerId,
    }
  }

  if (turnState.pending_riposte) return {
    ...turnState.pending_riposte,
    reactor_character_id: turnState.pending_riposte.reactor_character_id || playerId,
  }

  const attackReaction = turnState.pending_attack_reaction
  // Continuing an already-paid ray is a target decision, not a new reaction.
  // It must survive refresh even after this caster spent Counterspell or Ready.
  if (attackReaction?.trigger === 'ray_target_choice') return {
    ...attackReaction,
    reactor_character_id: attackReaction.reactor_character_id || playerId,
  }
  if (attackReaction?.trigger === 'fall_damage') return normalizePendingReactionPrompt({
    ...attackReaction,
    reactor_character_id: attackReaction.reactor_character_id || playerId,
  }, attackReaction.target_id)
  const closingAbsentAttack = attackReaction?.cancellation_reason === 'participant_absent'
    && ['before_damage', 'before_hit_confirmation'].includes(attackReaction.resolution_stage)
    && attackReaction.can_react === true
  const spellReaction = turnState.pending_spell_reaction
  const paidCounterCheck = isCounterspellCheck(spellReaction?.trigger)
  const mayShowAttackReaction = !turnState.reaction_used || closingAbsentAttack
  if (!mayShowAttackReaction && !paidCounterCheck) return null

  if (mayShowAttackReaction && ['incoming_attack', 'magic_missile', 'area_shared_damage', 'hazard_absorb'].includes(attackReaction?.trigger)
    && attackReaction.can_react !== false) {
    const targetId = attackReaction.attacker_id || attackReaction.target_id || null
    return normalizePendingReactionPrompt({
      ...attackReaction,
      reactor_character_id: attackReaction.reactor_character_id || playerId,
      target_id: targetId,
    }, targetId)
  }

  if ((paidCounterCheck || spellReaction?.trigger === 'spell_cast') && spellReaction.can_react !== false) {
    const targetId = spellReaction.target_id || spellReaction.caster_id || null
    return normalizePendingReactionPrompt({
      ...spellReaction,
      reactor_character_id: spellReaction.reactor_character_id || playerId,
      target_id: targetId,
    }, targetId)
  }

  return null
}

function normalizePendingReactionPrompt(prompt, targetId = null) {
  if (!prompt || !targetId || !Array.isArray(prompt.options)) return prompt
  return {
    ...prompt,
    options: prompt.options.map(option => ({
      ...option,
      target_id: option.target_id || targetId,
    })),
  }
}

export function resolveCombatReactionPrompt({
  turnState = null,
  playerId = null,
  reactionPrompt = null,
  playerCanReact = false,
} = {}) {
  const pendingReaction = getPendingReactionPrompt(turnState, playerId)
  if (pendingReaction) return pendingReaction
  if (playerCanReact && reactionPrompt) {
    const targetId = resolveReactionPromptTargetId(reactionPrompt)
    const normalizedPrompt = {
      ...reactionPrompt,
      reactor_character_id: reactionPrompt.reactor_character_id || playerId,
    }
    if (targetId) normalizedPrompt.target_id = targetId
    return normalizePendingReactionPrompt(normalizedPrompt, targetId)
  }
  return null
}
