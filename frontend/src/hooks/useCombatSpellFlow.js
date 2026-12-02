import { isBanishment, banishmentTargetError } from '../utils/banishment'
import { availableSorceryPoints, knownMetamagic, metamagicPointCost, withMetamagicRange } from '../utils/metamagic'
import { isAcidSplash, acidSplashTargetError } from '../utils/acidSplash'
import { isFireBolt } from '../utils/fireBolt'
import { isBlight } from '../utils/blightPlants'
import { spellRayCount, spellRayTargets, spellRayDisabledReason } from '../utils/spellRays'
import { spellMissileCount, spellMissileTargets, spellMissileDisabledReason } from '../utils/spellMissiles'
import { useCombatAudio } from '../audio/useCombatAudio'
import { useCallback, useEffect, useRef, useState } from 'react'
import { chromaticOrbChoiceError } from '../utils/chromaticOrb'
import { gameApi } from '../api/client'
import {
  applyActionResultEntityStates, collectSpellCastTargetIds, getCombatTurnToken,
  getMagicInitiateSpellCastInfo, getSpellCastDisabledReason, parseDiceNotation, slowTargetError, spellNameMatches,
  twinnedCureWoundsTargetError,
} from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatResultImpactSummary, buildCombatStateChangeSummary } from '../utils/combatLog'
import { getBardicInspiration } from '../utils/bardicInspiration'
import { wildFireballRolls } from '../utils/wildMagicFireball'
import { minorIllusionPlacementError } from '../utils/minorIllusion'
import { parseDisguiseAppearance } from '../utils/disguise'

function readCommand(key) {
  try {
    const command = JSON.parse(sessionStorage.getItem(key))
    // Older clients kept the chosen mode locally but omitted it from the request.
    if (command?.intent?.ray_targeting && !command.rayTargetingInRequest) delete command.intent.ray_targeting
    return command
  } catch { return null }
}
function saveCommand(key, command) {
  try {
    if (command) sessionStorage.setItem(key, JSON.stringify(command))
    else sessionStorage.removeItem(key)
  } catch { /* In-memory retries remain available. */ }
}
function confirmationOptions(pending) {
  const saved = pending?.confirmation_payload
  return saved ? { useBardicInspiration: saved.use_bardic_inspiration, bardicTargetId: saved.bardic_target_id } : {}
}

export function useCombatSpellFlow({
  sessionId, playerId, selectedTarget, isMultiplayer = false, aoeHover = null, isProcessing,
  canActThisTurn = true, processingRef, setIsProcessing, setSpellModalOpen,
  setError, setTurnState, setCombat, setPlayerSpellSlots, playerSpellSlots = null,
  setClassResources, addLog, setSelectedTarget, setCombatOver, showDice, combat,
  useBardicSpellSave = false, setUseBardicSpellSave, loadCombatSnapshot,
}) {
  const playResult = useCombatAudio(sessionId, isMultiplayer)
  const key = `combat-spell:${sessionId}:${playerId}:${combat?.combat_id}`
  const [retry, setRetry] = useState(null)
  const savedCommand = retry?.key === key ? retry.command : readCommand(key)
  const turnState = combat?.turn_states?.[playerId]
  const completedIds = turnState?.completed_slow_spell_ids
  const savedId = savedCommand?.pending?.pending_spell_id
  const completedLocally = completedIds?.includes(savedId)
    && savedCommand?.intent?.caster_id === playerId && savedCommand.intent.combat_id === combat?.combat_id
  const command = completedLocally ? null : savedCommand
  const serverPending = turnState?.pending_spell
  const pending = (completedIds?.includes(serverPending?.pending_spell_id) ? null : serverPending) || command?.pending
  useEffect(() => {
    if (!completedLocally) return
    if (readCommand(key)?.pending?.pending_spell_id === savedId) saveCommand(key, null)
    if (retry?.key === key && retry.command?.pending?.pending_spell_id === savedId) {
      setRetry({ key, command: null })
    }
  }, [completedLocally, key, retry, savedId])
  const activeKey = useRef(key)
  const flight = useRef(null)
  activeKey.current = key
  const remember = useCallback(value => {
    saveCommand(key, value)
    setRetry({ key, command: value })
  }, [key])

  const onSpellResolved = useCallback(result => {
    // A defender can be selected while the original caster's paid spell finishes.
    // Only its identified final receipt can consume that caster's local retry.
    const casterId = result?.caster_state?.entity_id || result?.caster_state?.target_id
    const waiting = ['pending_counterspell', 'pending_save', 'pending_defense', 'pending_damage',
      'pending_concentration', 'pending_retaliation', 'pending_riposte', 'pending_after_damage',
      'pending_movement', 'pending_maneuver', 'pending_pushing', 'awaiting_attack', 'awaiting_reaction']
    if (!casterId || !result.log_id || !result.pending_spell_id
      || result.combat_id !== combat?.combat_id || result.action === 'reaction_prompt'
      || waiting.some(flag => result[flag]) || result.reaction_prompt
      || result.banishment_return?.pending_reaction_id || result.caster_turn_state?.pending_spell) return
    const casterKey = `combat-spell:${sessionId}:${casterId}:${result.combat_id}`
    const original = retry?.key === casterKey ? retry.command : readCommand(casterKey)
    if (original?.pending?.pending_spell_id !== result.pending_spell_id
      || original.intent?.caster_id !== casterId || original.intent?.combat_id !== result.combat_id) return
    saveCommand(casterKey, null)
    setRetry(previous => previous?.key === casterKey || key === casterKey ? { key: casterKey, command: null } : previous)
  }, [combat?.combat_id, sessionId, key, retry])

  const handleCastSpell = useCallback(async (spell, level, placement = {}) => {
    if (!playerId || isProcessing || processingRef.current) return
    let saved = command
    if (placement.delayedSpellId) {
      if (pending || saved || !canActThisTurn || !combat?.combat_id) return
      const delayed = combat.turn_states?.[playerId]?.slow_spell_completions?.find(
        choice => choice.available && choice.pending_spell_id === placement.delayedSpellId)
      if (!delayed) return
      saved = { intent: { caster_id: playerId, combat_id: combat.combat_id },
        pending: delayed, options: {
          ...(placement.completionTargetIds ? { completionTargetIds: [...placement.completionTargetIds] } : {}),
          ...(placement.completionAoeCenter ? { completionAoeCenter: placement.completionAoeCenter } : {}),
          ...(placement.completionDestination ? { completionDestination: placement.completionDestination } : {}),
          ...(placement.completionAoeDirection ? { completionAoeDirection: placement.completionAoeDirection } : {}),
          ...(typeof placement.completionAreaIncludeOrigin === 'boolean' ? { completionAreaIncludeOrigin: placement.completionAreaIncludeOrigin } : {}),
          ...(typeof placement.completionAreaFaceOffsetFt === 'number' ? { completionAreaFaceOffsetFt: placement.completionAreaFaceOffsetFt } : {}),
        } }
      remember(saved)
    }
    if (!pending && !saved) {
      if (!spell || !canActThisTurn || !combat?.combat_id) return
      const caster = combat?.entities?.[playerId] || combat?.player
      const slotLabel = lvl => ['1st', '2nd', '3rd', '4th', '5th', '6th', '7th', '8th', '9th'][lvl - 1]

      const center = placement.aoe_center || aoeHover
      const illusion = spellNameMatches(spell, 'Minor Illusion')
      const disguise = spellNameMatches(spell, 'Disguise Self')
      const disguiseChoice = placement.disguise_cast
      // The picker already checked the chosen Disguise resource. The command
      // revalidates it on the server using current character state.
      const available = !disguise && !placement.spell_resource && playerSpellSlots ? lvl => (playerSpellSlots[slotLabel(lvl)] || 0)
        + (getMagicInitiateSpellCastInfo({ spell, character: caster, castLevel: lvl }).canUse ? 1 : 0) : null
      if (disguise && (!disguiseChoice?.resource || !parseDisguiseAppearance(disguiseChoice.appearance)?.outfit)) {
        setError('请选择易容术的外观与施法资源'); return
      }
      const illusionError = illusion ? minorIllusionPlacementError(placement.illusion_placement,
        combat.entity_positions?.[playerId]) : ''
      const areaSpell = { ...withMetamagicRange(spell, placement.metamagic),
        ...(typeof placement.area_include_origin === 'boolean' ? { area_include_origin: placement.area_include_origin } : {}),
        ...(typeof placement.area_face_offset_ft === 'number' ? { area_face_offset_ft: placement.area_face_offset_ft } : {}) }
      const castOptions = { spell: placement.metamagic === 'quickened' ? { ...areaSpell, casting_time: 'bonus_action' } : areaSpell,
        level, available, playerId, combat, metamagic: placement.metamagic, spellResource: placement.spell_resource }
      const twinned = placement.metamagic === 'twinned'
      const pairedTargets = twinned ? placement.target_ids : null
      if (twinned) {
        const reason = !knownMetamagic(caster).includes('twinned') ? '尚未学会孪生法术'
          : availableSorceryPoints(caster) < metamagicPointCost('twinned', level) ? '术法点不足'
            : twinnedCureWoundsTargetError(castOptions, pairedTargets)
        if (reason) { setError(reason); return }
      }
      const plannedRays = spellRayCount(spell, level) ? spellRayTargets(spell, level, placement.target_ids, selectedTarget) : null
      const rays = placement.ray_targeting === 'sequential' ? plannedRays?.slice(0, 1) : plannedRays
      const rayError = rays ? spellRayDisabledReason(castOptions, rays) : ''
      const banishIds = isBanishment(spell) ? placement.target_ids || (selectedTarget ? [selectedTarget] : []) : null
      const banishError = banishIds ? banishmentTargetError({ ids: banishIds, level, playerId, combat }) : ''
      const slowIds = spellNameMatches(spell, 'Slow') ? (placement.target_ids || []) : null
      const slowError = slowIds ? slowTargetError({ spell: areaSpell, ids: slowIds, playerId, combat, aoeHover: center }) : ''
      const acidIds = isAcidSplash(spell) ? placement.target_ids || (selectedTarget ? [selectedTarget] : []) : null
      const acidError = acidIds ? acidSplashTargetError({ ids: acidIds, playerId, combat }) : ''
      const missiles = spellMissileCount(spell, level) ? spellMissileTargets(spell, level, placement.target_ids, selectedTarget) : null
      const fireBoltTargets = isFireBolt(spell) && placement.target_ids ? placement.target_ids : null
      const blightTargets = isBlight(spell) && placement.target_ids ? placement.target_ids : null
      if (blightTargets && (!Array.isArray(blightTargets) || blightTargets.length !== 1)) {
        setError('枯萎术只能选择一个受术目标'); return
      }
      if (fireBoltTargets && (!Array.isArray(fireBoltTargets) || fireBoltTargets.length !== 1)) {
        setError('火焰射线只能选择一个攻击目标'); return
      }
      const missileError = missiles ? spellMissileDisabledReason(castOptions, missiles) : ''
      const blocked = illusionError || chromaticOrbChoiceError(spell, placement.spell_damage_type) || missileError || slowError || acidError || banishError || rayError || getSpellCastDisabledReason({
        ...castOptions,
        selectedTarget: disguise ? playerId : illusion ? null : blightTargets?.[0] || fireBoltTargets?.[0] || missiles?.[0] || slowIds?.[0] || acidIds?.[0] || banishIds?.[0] || rays?.[0] || pairedTargets?.[0] || selectedTarget,
        aoeHover: center, destination: placement.destination })
      if (blocked) { setError(blocked); return }
      const targetIds = disguise ? [playerId] : illusion ? [] : pairedTargets || blightTargets || fireBoltTargets || missiles || slowIds || acidIds || banishIds || rays || collectSpellCastTargetIds({ spell: areaSpell, selectedTarget, playerId, combat, aoeHover: center, level })
      const bardicTarget = targetIds.includes(selectedTarget) ? selectedTarget : (targetIds.length === 1 ? targetIds[0] : null)
      const bardicEntity = combat?.entities?.[bardicTarget] || (caster?.id === bardicTarget ? caster : null)
      const useBardic = Boolean(useBardicSpellSave && !spellNameMatches(spell, 'Hideous Laughter')
        && (spell.save || spell.save_ability || spell.saving_throw)
        && bardicTarget && getBardicInspiration(bardicEntity))
      if (useBardicSpellSave && !useBardic) setUseBardicSpellSave?.(false)
      const rayTargeting = rays && placement.ray_targeting
      saved = { intent: {
        request_id: crypto.randomUUID(), combat_id: combat.combat_id,
        expected_turn_token: getCombatTurnToken(combat), caster_id: playerId,
        spell_name: spell.name, spell_level: level, target_id: targetIds[0] || null, target_ids: targetIds,
        ...(spell.aoe && center ? { aoe_center: center } : {}),
        ...(illusion ? { illusion_placement: placement.illusion_placement } : {}),
        ...(disguise ? { disguise_cast: disguiseChoice } : {}),
        ...(placement.spell_resource ? { spell_resource: placement.spell_resource } : {}),
        ...(typeof placement.area_include_origin === 'boolean' ? { area_include_origin: placement.area_include_origin } : {}),
        ...(typeof placement.area_face_offset_ft === 'number' ? { area_face_offset_ft: placement.area_face_offset_ft } : {}),
        ...(spell.teleport_range ? { destination: placement.destination } : {}),
        ...(placement.metamagic ? { metamagic: placement.metamagic } : {}),
        ...(rayTargeting ? { ray_targeting: rayTargeting } : {}),
        ...(placement.spell_damage_type ? { spell_damage_type: placement.spell_damage_type } : {}),
      }, ...(rayTargeting ? { rayTargetingInRequest: true } : {}),
      options: useBardic ? { useBardicInspiration: true, bardicTargetId: bardicTarget } : {} }
      remember(saved)
    }
    processingRef.current = true
    const operation = Symbol('spell')
    flight.current = operation
    setIsProcessing(true)
    setSpellModalOpen(false)
    setError('')
    let refresh = true
    const stillActive = () => activeKey.current === key
    try {
      let prepared = pending || saved?.pending
      if (!prepared) {
        prepared = await gameApi.spellRoll(sessionId, saved.intent)
        saved = { ...saved, pending: prepared }
        remember(saved)
        if (!stillActive()) return
        const attack = prepared.attack_roll
        if (attack && saved?.intent?.spell_name !== '灼热射线' && saved?.intent?.spell_name !== 'Scorching Ray') showDice?.({ source: 'server', faces: 20, result: attack.d20,
          rolls: attack.d20_rolls || [attack.d20], count: attack.d20_rolls?.length || 1, label: '法术攻击检定' })
      }
      saved = { ...saved, pending: prepared, options: saved?.options || confirmationOptions(prepared) }
      remember(saved)
      const result = await gameApi.spellConfirm(sessionId, prepared.pending_spell_id, saved.options)
      if (result.action === 'reaction_prompt') {
        remember({ ...saved, waiting: true })
        return
      }
      remember(null)
      refresh = !result.combat_over
      if (!stillActive()) return
      // Old receipts restore the result through the paired snapshot, never stale resources.
      if (!command) {
        setCombat(previous => result.combat_revision < (previous?.combat_revision || 0)
          ? previous : applyActionResultEntityStates(previous, result))
        if (result.turn_state) setTurnState(result.turn_state)
        if (result.remaining_slots) setPlayerSpellSlots(result.remaining_slots)
        const resources = result.caster_state?.class_resources || result.actor_state?.class_resources || result.class_resources
        if (resources) setClassResources?.(resources)
      }
      playResult(result, { recovery: Boolean(command || pending),
        eventId: `${sessionId}:spell:${prepared.pending_spell_id}`, fallback: 'spell' })
      const detail = result.dice_detail || {}
      if (detail.slow_spell_delayed) showDice?.({ source: 'server', faces: 20,
        result: detail.slow_spell_roll, rolls: [detail.slow_spell_roll], count: 1, label: '迟缓施法检定' })
      // New proposals have no attack dice until the casting counter window ends.
      // Old saved proposals may already have shown their authoritative roll.
      const resolvedAttack = detail.attack_roll
      if (resolvedAttack && !prepared.attack_roll) showDice?.({ source: 'server', faces: 20,
        result: resolvedAttack.d20, rolls: resolvedAttack.d20_rolls || [resolvedAttack.d20],
        count: resolvedAttack.d20_rolls?.length || 1, label: '法术攻击检定' })
      for (const ray of detail.rays || []) {
        const attack = ray.attack_roll
        if (attack) showDice?.({ source: 'server', faces: 20, result: attack.d20,
          rolls: attack.d20_rolls || [attack.d20], count: attack.d20_rolls?.length || 1, label: `第 ${ray.index} 束法术攻击` })
        for (const die of [ray.dice_detail?.base_roll, ...(ray.dice_detail?.crit_rolls || [])].filter(Boolean)) {
          showDice?.({ source: 'server', faces: 6, result: die.total, rolls: die.rolls,
            count: die.rolls?.length || 1, label: `第 ${ray.index} 束火焰伤害` })
        }
      }
      for (const die of [detail.base_roll, ...(detail.extra_rolls || []), ...(detail.crit_rolls || []), ...(detail.hit_rider_rolls || [])].filter(Boolean)) {
        const { faces } = parseDiceNotation(die.notation || prepared.damage_dice || prepared.heal_dice || '1d6')
        showDice?.({ source: 'server', faces, result: die.total, rolls: die.rolls,
          count: die.rolls?.length || 1, label: die.label || prepared.spell_name || saved?.intent?.spell_name || '法术结算' })
      }
      for (const die of wildFireballRolls(result)) {
        const { faces } = parseDiceNotation(die.notation)
        showDice?.({ source: 'server', faces, result: die.total, rolls: die.rolls,
          count: die.rolls.length, label: '狂野魔法火球术' })
      }
      if (result.target_state?.save?.bardic_inspiration?.spent) setUseBardicSpellSave?.(false)
      if (detail.maneuver_damage) {
        const die = detail.maneuver_damage
        showDice?.({ source: 'server', faces: die.faces, result: die.total, rolls: die.rolls,
          count: die.count, label: die.label || '战技追加伤害' })
      }
      const impact = buildCombatResultImpactSummary(result)
      addLog({ ...(result.log_id ? { id: result.log_id } : {}),
        role: result.log_role || 'player', content: result.narration, log_type: 'combat',
        dice_result: result.dice_result || result.log_dice_result || null,
        ...(impact.length ? { impact_summary: impact } : {}), state_changes: buildCombatStateChangeSummary(result) })
      const wild = result.wild_magic_check
      if (wild) {
        if (typeof wild.d20 === 'number') showDice?.({ source: 'server', faces: 20, result: wild.d20,
          rolls: [wild.d20], count: 1, label: '野蛮魔法检测' })
        addLog({ role: 'system', log_type: 'system', content: wild.triggered || wild.forced
          ? `野蛮魔法涌动${wild.surge_roll ? ` #${wild.surge_roll}` : ''}：${result.wild_magic_surge?.effect || '已结算'}`
          : `野蛮魔法检测：d20=${wild.d20}，未触发涌动` })
      }
      setSelectedTarget(null)
      if (result.combat_over) setCombatOver(result.outcome)
    } catch (error) {
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) remember(null)
      if (stillActive()) setError(formatCombatError(error))
    } finally {
      if (refresh && stillActive()) {
        try { await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: false }) }
        catch (error) { setError(formatCombatError(error)) }
      }
      if (flight.current === operation) {
        processingRef.current = false
        setIsProcessing(false)
      }
    }
  }, [sessionId, playResult, playerId, selectedTarget, aoeHover, isProcessing, canActThisTurn, processingRef,
    setIsProcessing, setSpellModalOpen, setError, setTurnState, setCombat, setPlayerSpellSlots, playerSpellSlots,
    setClassResources, addLog, setSelectedTarget, setCombatOver, showDice, combat, useBardicSpellSave,
    setUseBardicSpellSave, loadCombatSnapshot, key, command, pending, remember])

  return { handleCastSpell, onSpellResolved, spellNeedsRecovery: Boolean(command || pending),
    spellWaiting: Boolean(command?.waiting || pending?.pending_counterspell || pending?.pending_defense || pending?.save_resolution) }
}
