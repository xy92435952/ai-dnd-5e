import { useEffect, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { getCombatTurnToken } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { getCuttingWordsAbilityCheckOption } from '../utils/combatSkillActions'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

function readChoice(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

export function useCombatCheckActions({ sessionId, combat, actorId, actor, canActThisTurn,
  isProcessing, processingRef, setIsProcessing, setError, onLoadCombat, showDice, addLog,
  chooseCuttingWords }) {
  const key = `combat-check-command:${sessionId}`
  const [saved, setSaved] = useState(null)
  const localFlight = useRef(false)
  const flight = processingRef || localFlight
  const activeKey = useRef(key)
  activeKey.current = key
  const generation = useRef(0)
  useEffect(() => () => {
    generation.current += 1
    flight.current = false
    setIsProcessing?.(false)
  }, [key, flight, setIsProcessing])
  const choice = saved?.key === key ? saved.choice : readChoice(key)

  async function handleCheckAction(intent) {
    if (isProcessing || flight.current) return false
    let command = choice
    if (!command && (!intent || !canActThisTurn || !actorId)) return false
    const life = generation.current
    const current = () => activeKey.current === key && generation.current === life
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
      } catch { /* Keep in-memory recovery if storage is unavailable. */ }
      if (current()) setSaved({ key, choice: value })
    }
    flight.current = true
    setIsProcessing?.(true)
    setError('')
    try {
      if (!command) {
        const token = getCombatTurnToken(combat)
        if (!combat?.combat_id || !token) throw new Error('请先同步战斗状态。')
        // Capture the actor, target and turn before waiting for any choice dialog.
        const body = { combat_id: combat.combat_id, expected_turn_token: token,
          request_id: globalThis.crypto?.randomUUID?.() || `check-${Date.now()}-${Math.random()}` }
        command = { kind: intent.kind, body }
        if (intent.kind === 'ready_attack') {
          Object.assign(body, { entity_id: actorId, target_id: intent.targetId,
            is_ranged: Boolean(intent.isRanged) })
          if (intent.precision) body.attack_maneuver = 'precision'
          else if (intent.attackManeuver === 'lunging' && !intent.isRanged) body.attack_maneuver = 'lunging'
        } else if (intent.kind === 'ready_spell') {
          Object.assign(body, { entity_id: actorId, target_id: intent.targetId,
            action_type: 'spell', spell_name: intent.spellName, spell_level: intent.spellLevel })
          if (intent.illusionPlacement) body.illusion_placement = intent.illusionPlacement
          if (intent.disguiseCast) body.disguise_cast = intent.disguiseCast
          if (intent.spellResource) body.spell_resource = intent.spellResource
          if (intent.trigger) body.trigger = intent.trigger
          if (intent.triggerMatch) body.trigger_match = intent.triggerMatch
          if (intent.triggerSquare) body.trigger_square = intent.triggerSquare
          if (intent.rayTargeting) body.ray_targeting = intent.rayTargeting
          if (intent.spellDamageType) body.spell_damage_type = intent.spellDamageType
          if (intent.metamagic) body.metamagic = intent.metamagic
          if (intent.spellTargetId) body.spell_target_id = intent.spellTargetId
          if (intent.aoeCenter) body.aoe_center = intent.aoeCenter
          if (intent.aoeDirection) body.aoe_direction = intent.aoeDirection
          if (typeof intent.areaIncludeOrigin === 'boolean') body.area_include_origin = intent.areaIncludeOrigin
          if (typeof intent.areaFaceOffsetFt === 'number') body.area_face_offset_ft = intent.areaFaceOffsetFt
        } else if (intent.kind === 'ready_move') {
          Object.assign(body, { entity_id: intent.actorId || actorId, target_id: intent.targetId,
            move_to_x: intent.x, move_to_y: intent.y, trigger: intent.trigger || 'target_moves' })
          if (intent.triggerMatch) body.trigger_match = intent.triggerMatch
          if (intent.conditionText) body.condition_text = intent.conditionText
          if (intent.evasiveFootwork) body.evasive_footwork = true
        } else if (intent.kind === 'move') {
          Object.assign(body,{entity_id:actorId,to_x:intent.x,to_y:intent.y})
          if (intent.evasiveFootwork) body.evasive_footwork = true
          if (intent.jumpMode) body.jump_mode = intent.jumpMode
        } else if (['rescue_drag','release_rescue'].includes(intent.kind)) {
          Object.assign(body,{entity_id:actorId,action_text:intent.kind,target_id:intent.targetId || null})
        } else if (intent.kind === 'inspect') {
          Object.assign(body, { character_id: actorId, target_id: intent.targetId,
            skill: intent.skill || 'investigation' })
        } else {
          if (intent.kind === 'grapple_escape') {
            if (intent.sourceId) body.source_id = intent.sourceId
            if (intent.skill) body.skill = intent.skill
          } else if (['grapple', 'shove'].includes(intent.kind)) {
            Object.assign(body, { action_type: intent.kind, target_id: intent.targetId,
              shove_type: intent.shoveType || 'prone' })
          } else throw new Error('未知检定行动。')
          const option = getCuttingWordsAbilityCheckOption({ ...actor,
            turn_state: combat?.turn_states?.[actorId] })
          body.use_cutting_words = Boolean(option && await chooseCuttingWords?.({ ...option,
            actionType: intent.kind, targetId: intent.targetId }))
          if (!current()) return false
        }
        remember(command)
      }
      const result = ['ready_attack', 'ready_spell', 'ready_move'].includes(command.kind)
        ? await gameApi.readyAction(sessionId, command.body.entity_id, command.body.target_id, {
          combatId: command.body.combat_id, expectedTurnToken: command.body.expected_turn_token,
          requestId: command.body.request_id,
          ...(command.kind !== 'ready_move' ? { isRanged: command.body.is_ranged,
            attackManeuver: command.body.attack_maneuver } : {}),
          ...(command.kind === 'ready_spell' ? { actionType: 'spell', spellName: command.body.spell_name,
            spellLevel: command.body.spell_level,
            ...(command.body.illusion_placement ? { illusionPlacement: command.body.illusion_placement } : {}),
            ...(command.body.disguise_cast ? { disguiseCast: command.body.disguise_cast } : {}),
            ...(command.body.spell_resource ? { spellResource: command.body.spell_resource } : {}),
            ...(command.body.trigger ? { trigger: command.body.trigger } : {}),
            ...(command.body.trigger_match ? { triggerMatch: command.body.trigger_match } : {}),
            ...(command.body.trigger_square ? { triggerSquare: command.body.trigger_square } : {}),
            ...(command.body.aoe_center ? { aoeCenter: command.body.aoe_center } : {}),
            ...(command.body.aoe_direction ? { aoeDirection: command.body.aoe_direction } : {}),
            ...(typeof command.body.area_include_origin === 'boolean' ? { areaIncludeOrigin: command.body.area_include_origin } : {}),
            ...(typeof command.body.area_face_offset_ft === 'number' ? { areaFaceOffsetFt: command.body.area_face_offset_ft } : {}),
            ...(command.body.spell_target_id ? { spellTargetId: command.body.spell_target_id } : {}),
            ...(command.body.spell_damage_type ? { spellDamageType: command.body.spell_damage_type } : {}),
            ...(command.body.metamagic ? { metamagic: command.body.metamagic } : {}),
            ...(command.body.ray_targeting ? { rayTargeting: command.body.ray_targeting } : {}) } : {}),
          ...(command.kind === 'ready_move' ? { actionType: 'move', trigger: command.body.trigger,
            moveToX: command.body.move_to_x, moveToY: command.body.move_to_y,
            ...(command.body.trigger_match ? { triggerMatch: command.body.trigger_match } : {}),
            ...(command.body.condition_text ? { conditionText: command.body.condition_text } : {}),
            ...(command.body.evasive_footwork ? { evasiveFootwork: true } : {}) } : {}) })
        : command.kind === 'move'
        ? await gameApi.move(sessionId,command.body.entity_id,command.body.to_x,command.body.to_y,command.body.expected_turn_token,
          {request_id:command.body.request_id,combat_id:command.body.combat_id,
            ...(command.body.evasive_footwork != null ? { evasive_footwork: command.body.evasive_footwork } : {}),
            ...(command.body.jump_mode ? { jump_mode: command.body.jump_mode } : {})})
        : ['rescue_drag','release_rescue'].includes(command.kind)
        ? await gameApi.rescueAlly(sessionId,command.body)
        : command.kind === 'inspect'
        ? await gameApi.inspectEnemy(sessionId, command.body)
        : command.kind === 'grapple_escape'
          ? await gameApi.grappleEscape(sessionId, command.body)
          : await gameApi.grappleShove(sessionId, command.body)
      if (!current()) return false
      if (!command.logged && command.kind === 'move' && result.movement?.evasive_footwork) {
        const die = result.movement.evasive_footwork
        showDice?.({ source: 'server', faces: die.faces, result: die.total, rolls: die.rolls,
          count: 1, label: '闪避步法：本次移动护甲加值' })
        command = { ...command, logged: true }
        remember(command)
      }
      if (!command.logged && command.kind !== 'move') {
        const cutting = result.cutting_words
        if (cutting?.spent && Number.isFinite(cutting.roll)) {
          const faces = Number(String(cutting.die).replace(/^d/, ''))
          if ([6, 8, 10, 12].includes(faces)) showDice?.({ source: 'server', faces,
            result: cutting.roll, label: `Cutting Words d${faces}`, count: 1 })
        }
        const narration = command.kind === 'inspect'
          ? `Inspect ${result.target_name || command.body.target_id}: ${result.check?.total} vs DC ${result.dc} (${result.success ? 'success' : 'failed'})`
          : result.narration
        if (narration) addLog?.({ role: command.kind === 'inspect' ? 'system' : 'player',
          content: narration, log_type: command.kind === 'inspect' ? 'dice' : 'combat',
          dice_result: result.dice_result || (command.kind === 'ready_move' && result.ready_action
            ? { type: 'ready_action_declared', ready_action: result.ready_action } : undefined),
          state_changes: buildCombatStateChangeSummary(result, { targetName: result.target_name || result.ready_action?.target_name }) })
        command = { ...command, logged: true }
        remember(command)
      }
      // The receipt may predate a new turn, controller or battle. Never merge its
      // old combat, conditions or resources over the latest accepted snapshot.
      const fresh = await onLoadCombat?.({ throwOnError: true, scheduleAi: !['move', 'ready_move', 'rescue_drag', 'release_rescue'].includes(command.kind) })
      if (!fresh) throw new Error('尚未确认最新战斗状态，请重试取回行动结果。')
      if (!current()) return false
      remember(null)
      if (command.kind !== 'move') return true
      if (!Object.hasOwn(fresh, 'combat')) return result
      return { ...result, combat: fresh.combat, combat_over: Boolean(fresh.combatEnded || fresh.combat === null),
        turn_state: fresh.combat?.turn_states?.[command.body.entity_id],
        entity_positions: fresh.combat?.entity_positions || result.entity_positions }
    } catch (error) {
      if (!current()) return false
      const status = error.response?.status ?? error.status
      const rejected = status >= 400 && status < 500 && status !== 408 && status !== 429
      if (rejected) remember(null)
      setError(formatCombatError(error))
      if (rejected) {
        try { await onLoadCombat?.({ throwOnError: true, scheduleAi: true }) }
        catch (refreshError) { if (current()) setError(formatCombatError(refreshError)) }
      }
      return false
    } finally {
      if (current()) { flight.current = false; setIsProcessing?.(false) }
    }
  }

  return { handleCheckAction, handleRecoverCheck: () => handleCheckAction(),
    checkNeedsRecovery: Boolean(choice) }
}
