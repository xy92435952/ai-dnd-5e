import { useCombatAudio } from '../audio/useCombatAudio'
import { useCallback, useMemo, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates, formatWeaponResourceLog, getCombatTurnToken, parseDiceNotation } from '../utils/combat'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'
import { getLuckyPointsRemaining } from '../utils/lucky'
import { getBardicInspiration } from '../utils/bardicInspiration'

function readCommand(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

function saveCommand(key, command) {
  try {
    if (command) sessionStorage.setItem(key, JSON.stringify(command))
    else sessionStorage.removeItem(key)
  } catch { /* The in-memory copy still supports retry when storage is unavailable. */ }
}

function buildAttackLogDice(atkResult, hit) {
  const fallbackDisadvantageSources = atkResult.defender_interception
    ? ['defender interception']
    : []
  const disadvantageSources = atkResult.disadvantage_sources || fallbackDisadvantageSources
  const hasDisadvantage = Boolean(atkResult.disadvantage) || (
    Boolean(atkResult.defender_interception) && !atkResult.advantage
  )

  return {
    d20: atkResult.d20,
    d20_rolls: atkResult.d20_rolls || null,
    selected_d20: atkResult.selected_d20 || null,
    other_roll: atkResult.other_roll || null,
    d20_selection: atkResult.d20_selection || null,
    attack_bonus: atkResult.attack_bonus,
    attack_total: atkResult.attack_total,
    target_ac: atkResult.target_ac,
    cover_bonus: atkResult.cover_bonus || 0,
    hit,
    is_crit: hit ? atkResult.is_crit : false,
    is_fumble: hit ? false : atkResult.is_fumble,
    advantage: Boolean(atkResult.advantage),
    disadvantage: hasDisadvantage,
    advantage_sources: atkResult.advantage_sources || [],
    disadvantage_sources: disadvantageSources,
    roll_state: atkResult.roll_state,
    ...(atkResult.lucky ? { lucky: atkResult.lucky } : {}),
    ...(atkResult.bardic_inspiration ? { bardic_inspiration: atkResult.bardic_inspiration } : {}),
    ...(atkResult.maneuver ? { maneuver: atkResult.maneuver } : {}),
    ...(atkResult.defender_interception
      ? {
          defender_interception: atkResult.defender_interception,
        }
      : {}),
  }
}

export function useCombatAttackFlow({
  sessionId, playerId, selectedTarget, isRanged, nonLethal = false, isMultiplayer = false, selectedWeaponName, combat,
  isProcessing, canActThisTurn = true, isPlayerTurn, processingRef,
  setIsProcessing, setError, showDice, addLog, setTurnState, setCombat,
  setSelectedTarget, setSmitePrompt, setCombatOver, loadCombatSnapshot,
  classResources = {}, useLuckyAttack = false, setUseLuckyAttack,
  useBardicAttack = false, setUseBardicAttack, setClassResources,
  setReactionPrompt,
}) {
  const playResult = useCombatAudio(sessionId, isMultiplayer)
  const key = `combat-attack:${sessionId}:${playerId}:${combat?.combat_id}`
  const [retry, setRetry] = useState(null)
  const serverIntent = combat?.turn_states?.[playerId]?.pending_attack_intent
  const command = useMemo(() => (retry?.key === key ? retry.command : readCommand(key))
    || (serverIntent ? { intent: serverIntent } : null), [retry, key, serverIntent])
  const serverPending = combat?.turn_states?.[playerId]?.pending_attack
  // A returned damage wait can be newer than the last accepted GET.
  const savedDamage = command?.pending?.pending_damage ? command.pending : null
  const savedRevision = savedDamage?.combat_revision
  const snapshotRevision = combat?.combat_revision
  const showSavedDamage = savedDamage && (Number.isInteger(savedRevision) && Number.isInteger(snapshotRevision)
    ? snapshotRevision < savedRevision : !serverPending)
  const pending = showSavedDamage ? savedDamage : serverPending
  const pendingAttack = pending?.hit || pending?.maneuver_prompt || pending?.pending_riposte ? pending : command?.pending
  const recoverPaidSweep = savedDamage?.pending_after_damage && savedDamage.maneuver?.name === 'sweeping'
    && !showSavedDamage && !serverPending
  const activeKey = useRef(key)
  const flight = useRef(null)
  activeKey.current = key
  const remember = useCallback(value => {
    saveCommand(key, value)
    setRetry({ key, command: value })
  }, [key])
  const onAttackManeuverResolved = useCallback(() => remember(null), [remember])

  const handleAttack = useCallback(async (options = {}) => {
    if (!playerId || isProcessing || processingRef.current) return
    if (!pendingAttack && !command && (
      !selectedTarget || !combat?.combat_id || !canActThisTurn || !isPlayerTurn(combat)
    )) return
    processingRef.current = true
    const operation = Symbol('attack')
    flight.current = operation
    setIsProcessing(true)
    setError('')
    let saved = command
    let needsRefresh = false
    let completed = false
    const stillActive = () => activeKey.current === key
    try {
      let attack = pendingAttack
      // Re-read the original receipt if another device may have resolved this choice.
      if ((attack?.pending_maneuver || attack?.pending_save) && saved?.intent && !serverPending && !recoverPaidSweep) attack = null
      if (!attack) {
        if (!saved) {
          saved = { intent: {
            request_id: crypto.randomUUID(), combat_id: combat.combat_id,
            expected_turn_token: getCombatTurnToken(combat), entity_id: playerId,
            target_id: selectedTarget, action_type: !options.isOffhand && isRanged ? 'ranged' : 'melee',
            is_offhand: Boolean(options.isOffhand), weapon_name: options.isOffhand ? null : selectedWeaponName || null,
            ...(options.useWarMagic ? { use_war_magic: true } : {}),
            ...(nonLethal && (!isRanged || options.isOffhand) ? { non_lethal: true } : {}),
            ...(options.maneuver ? { maneuver: options.maneuver } : {}),
            use_lucky: Boolean(useLuckyAttack && getLuckyPointsRemaining(classResources) > 0),
            use_bardic_inspiration: Boolean(useBardicAttack && getBardicInspiration(classResources)),
          } }
          if (useLuckyAttack && !saved.intent.use_lucky) setUseLuckyAttack?.(false)
          if (useBardicAttack && !saved.intent.use_bardic_inspiration) setUseBardicAttack?.(false)
          remember(saved)
        }
        const result = await gameApi.attackRoll(sessionId, saved.intent)
        needsRefresh = true
        if (result.awaiting_attack) {
          remember({ intent: saved.intent })
          if (!stillActive()) return
          setReactionPrompt?.(result.reaction_prompt || null)
          addLog({ role: 'player', content: result.narration || '等待护卫选择，尚未掷骰。',
            log_type: 'combat', rule_result: '等待护卫选择', dice_result: result.dice_result })
          return
        }
        if (result.resolution === 'interrupted') {
          remember(null)
          completed = true
          if (stillActive()) addLog({ role: 'system', content: result.narration, log_type: 'combat' })
          return
        }
        const attackRolls = result.d20_rolls || [result.d20]
        const attackDice = [result.d20, result.other_roll, ...attackRolls].join(':')
        const showAttack = stillActive() && saved.shownAttackDice !== attackDice
        if (result.hit || result.pending_maneuver || result.pending_riposte) {
          attack = result
          saved = { ...saved, pending: result, ...(showAttack ? { shownAttackDice: attackDice } : {}) }
          remember(saved)
        } else {
          remember(null)
          completed = true
        }
        if (!stillActive()) return
        // A receipt can describe an older revision. Refresh the authoritative sheet
        // below instead of applying its resource/turn snapshot when retrying.
        if (!command) {
          if (result.turn_state) setTurnState(result.turn_state)
          if (result.class_resources) setClassResources?.(result.class_resources)
        }
        if (result.lucky?.spent) setUseLuckyAttack?.(false)
        if (result.bardic_inspiration?.spent) setUseBardicAttack?.(false)
        const weaponLog = formatWeaponResourceLog(result.weapon_resource)
        if (weaponLog) addLog({ role: 'system', content: weaponLog, log_type: 'system' })
        if (showAttack) showDice({ source: 'server', faces: 20, result: result.d20,
          rolls: attackRolls, otherRoll: result.other_roll, count: attackRolls.length || 1,
          label: result.maneuver?.name === 'precision' ? `攻击检定（精准 +${result.maneuver.roll}）` : '攻击检定' })
        if (!result.hit && !result.pending_maneuver) playResult(result, { recovery: Boolean(command), eventId: saved.intent.request_id })
        addLog({ role: 'player', content: result.narration || (
          `${result.attacker_name} 攻击 ${result.target_name}：${result.hit ? '命中' : '未命中'}（${result.attack_total} vs AC${result.target_ac}）`
        ), log_type: 'combat', dice_result: { attack: buildAttackLogDice(result, result.hit) },
        rule_result: result.pending_riposte ? '攻击未命中，等待反击及后续选择'
          : result.pending_counterspell ? '等待护盾术的反制结算'
          : result.pending_defense ? '等待目标防御选择' : result.pending_maneuver ? '等待战技选择' : result.hit ? (result.is_crit ? '暴击命中' : '攻击命中') : '攻击未命中',
        state_changes: buildCombatStateChangeSummary(result),
        })
        if (result.pending_maneuver) {
          setReactionPrompt?.(result.reaction_prompt)
          return
        }
        if (result.pending_riposte) {
          setReactionPrompt?.(result.reaction_prompt || null)
          return
        }
        if (!result.hit) return
        if (result.pending_defense) {
          setReactionPrompt?.(result.reaction_prompt || null)
          return
        }
      }

      if (attack.maneuver_prompt || attack.pending_maneuver) {
        setReactionPrompt?.(attack.maneuver_prompt || attack.reaction_prompt)
        needsRefresh = true
        return
      }
      // The hit can come from a snapshot after the original attack intent was
      // cleared. Once the push has finished on the server, confirm its already
      // paid damage using the saved hit ID.
      const recoverPaidPush = !serverPending && !saved?.intent && attack.pending_pushing && attack.pending_attack_id
      if ((attack.pending_save || attack.maneuver?.save_pending) && !recoverPaidPush && !recoverPaidSweep) {
        setError(attack.pending_return ? '原攻击伤害已经结算，正在等待返场危险或准备动作；可以刷新进度。'
          : attack.pending_after_damage && attack.pending_counterspell && attack.maneuver?.name === 'sweeping'
            ? '主目标伤害已经结算，横扫次目标正在等待反制法术结算；可以刷新进度。'
          : attack.pending_after_damage ? '原攻击伤害已经结算，正在等待伤后反应及豁免选择；可以刷新进度。'
          : attack.pending_pushing ? '原攻击伤害已经结算，正在等待推离途中的豁免或反应；可以刷新进度。'
          : attack.pending_riposte ? '原攻击未命中，正在等待反击及后续选择；可以刷新进度。'
          : attack.pending_retaliation ? '原攻击伤害已经结算，正在等待反伤减免选择；可以刷新进度。'
          : attack.pending_concentration ? '伤害已经结算，正在等待专注豁免选择；可以刷新进度。'
          : attack.pending_weapon_dice ? '武器伤害骰已保存，请先完成巨武器战斗的逐骰选择。'
          : attack.pending_damage && attack.pending_counterspell ? '伤害骰已保存，正在等待反制法术结算；可以刷新进度。'
          : attack.pending_damage ? '伤害已经掷出，正在等待目标选择伤害减免；可以刷新进度。'
          : attack.pending_counterspell ? '正在等待护盾术的反制结算；选择完成后可继续结算本次攻击。'
          : attack.pending_defense ? '正在等待目标选择护盾术；选择完成后可继续结算本次攻击。'
          : '正在等待目标完成战技豁免；选择完成后可继续结算本次攻击。')
        needsRefresh = true
        return
      }

      // Persist a snapshot-recovered hit before submitting damage too. This also
      // recovers a lost winning-hit response after CombatState has been deleted.
      const damageNonLethal = saved?.damageNonLethal ?? Boolean(
        saved?.intent?.non_lethal || attack.non_lethal || (nonLethal && !(attack.is_ranged ?? isRanged)))
      saved = { ...saved, pending: attack, damageNonLethal }
      remember(saved)
      const damage = damageNonLethal
        ? await gameApi.damageRoll(sessionId, attack.pending_attack_id, { non_lethal: true })
        : await gameApi.damageRoll(sessionId, attack.pending_attack_id)
      const { faces } = parseDiceNotation(damage.damage_dice || attack.damage_dice || '1d8')
      const rolls = [...(damage.damage_rolls || []), ...(damage.critical_damage_rolls || [])]
      const rerolls = (damage.damage_roll?.gwf_choices || []).map(({ index, result }) => `${index}=${result}`)
      const damageDice = [faces, ...rolls, ...rerolls].join(':')
      const showDamage = stillActive() && rolls.length > 0 && saved.shownDamageDice !== damageDice
      if (showDamage) saved = { ...saved, shownDamageDice: damageDice }
      const sweepingPending = damage.sweeping_attack?.awaiting_damage && damage.pending_after_damage
      if (damage.pending_damage && !sweepingPending) {
        remember({ ...saved, pending: { ...attack, pending_save: true, pending_damage: true,
          combat_revision: damage.combat_revision ?? attack.combat_revision,
          pending_defense: Boolean(damage.pending_defense), pending_counterspell: Boolean(damage.pending_counterspell),
          pending_weapon_dice: Boolean(damage.pending_weapon_dice) } })
        needsRefresh = true
        if (!stillActive()) return
        setReactionPrompt?.(damage.reaction_prompt || null)
        if (showDamage) showDice({ source: 'server', faces, result: rolls.reduce((a, b) => a + b, 0),
          rolls, count: rolls.length, label: damage.pending_weapon_dice ? '武器伤害骰（等待逐骰选择）' : '伤害骰（等待减免选择）' })
        if (!command?.pending?.pending_damage) {
          addLog({ role: 'player', log_type: 'combat', content: damage.narration,
            dice_result: damage.dice_result, rule_result: damage.pending_weapon_dice ? '等待逐骰选择，尚未扣除HP'
              : damage.pending_counterspell ? '等待反制法术结算，尚未扣除HP' : '等待伤害减免，尚未扣除HP' })
        }
        return
      }
      const returnPending = Boolean(damage.return_attack && damage.banishment_return?.pending_reaction_id)
      const aftermathPending = returnPending || damage.pending_concentration || damage.pending_retaliation || damage.pending_after_damage || damage.pending_pushing
      if (aftermathPending) {
        remember({ ...saved, pending: { ...attack, pending_save: true,
          pending_concentration: Boolean(damage.pending_concentration), pending_retaliation: Boolean(damage.pending_retaliation),
          pending_after_damage: Boolean(damage.pending_after_damage), pending_pushing: Boolean(damage.pending_pushing),
          pending_return: returnPending, pending_damage: Boolean(sweepingPending && damage.pending_damage),
          ...(sweepingPending ? { combat_revision: damage.combat_revision ?? attack.combat_revision,
            pending_defense: Boolean(damage.pending_defense), pending_counterspell: Boolean(damage.pending_counterspell) } : {}) } })
      } else {
        remember(null)
        completed = true
      }
      needsRefresh = !damage.combat_over
      if (!stillActive()) return
      if (aftermathPending) setReactionPrompt?.(damage.reaction_prompt || null)
      if (damage.resolution === 'interrupted') {
        addLog({ role: 'system', content: damage.narration, log_type: 'combat',
          dice_result: damage.dice_result, rule_result: '攻击已取消' })
        return
      }
      playResult(damage, { recovery: Boolean(command || pendingAttack),
        eventId: `${sessionId}:damage:${attack.pending_attack_id}`, fallback: damage.is_crit ? 'crit' : 'hit' })
      if (showDamage) showDice({ source: 'server', faces, result: rolls.reduce((a, b) => a + b, 0),
        rolls, count: rolls.length,
        label: `${damage.is_crit ? '伤害骰（暴击）' : '伤害骰'}${damage.maneuver_damage
          ? ` · ${{ trip: '绊摔', goading: '挑衅', menacing: '威吓', pushing: '推离', lunging: '突刺', disarm: '缴械', distracting: '扰乱', maneuvering: '机动', feinting: '佯攻' }[damage.maneuver_damage.name] || '战技'} d${damage.maneuver_damage.faces}：${damage.maneuver_damage.rolls.join('+')}` : ''}${damage.sweeping_attack
          ? ` · 横扫：${damage.sweeping_attack.damage_roll.total}` : ''}`,
      })
      if (!command) {
        setCombat(previous => {
          if (damage.combat_revision < (previous?.combat_revision || 0)) return previous
          return applyActionResultEntityStates(previous, damage)
        })
        if (damage.turn_state) setTurnState(damage.turn_state)
      }
      addLog({ role: 'player', content: damage.narration, log_type: 'combat',
        dice_result: { damage: damage.damage_total, total_damage: damage.total_damage,
          ...(damage.damage_resolution_components ? { damage_resolution_components: damage.damage_resolution_components } : {}),
          ...(damage.maneuver_damage ? { maneuver_damage: damage.maneuver_damage } : {}),
          ...(damage.maneuver_effect ? { maneuver_effect: damage.maneuver_effect } : {}),
          ...(damage.sweeping_attack ? { sweeping_attack: damage.sweeping_attack } : {}) },
        rule_result: `实际伤害 ${damage.total_damage}${sweepingPending
          ? `；主目标伤害已结算，横扫次目标等待${damage.pending_counterspell ? '反制法术' : '减免选择'}`
          : returnPending ? '；原攻击已结算，等待返场危险或准备动作' : damage.pending_after_damage ? '；原攻击已结算，等待伤后反应' : damage.pending_pushing ? '；原攻击已结算，等待推离途中的豁免或反应' : damage.pending_retaliation ? '；原攻击已结算，等待反伤减免' : damage.pending_concentration ? '；等待专注豁免，已扣除HP' : ''}`,
        state_changes: buildCombatStateChangeSummary(damage, { targetName: attack.target_name }),
      })
      if (damage.sneak_attack_damage > 0) addLog({ role: 'system', log_type: 'system',
        content: `偷袭！额外造成 ${damage.sneak_attack_damage} 点伤害` })
      if (damage.can_smite && !command) setSmitePrompt({
        show: true, targetId: damage.target_id, isCrit: Boolean(damage.is_crit),
        pendingSmiteId: damage.turn_state?.pending_smite?.pending_smite_id,
        turnToken: damage.turn_state?.pending_smite?.turn_token,
        targetIsUndeadOrFiend: Boolean(damage.turn_state?.pending_smite?.target_is_undead_or_fiend),
      })
      if (damage.combat_over) setCombatOver(damage.outcome)
    } catch (error) {
      needsRefresh = true
      // Definitive rejection clears this local attempt; a saved server-side hit
      // remains available from the refreshed snapshot. Transport/5xx errors retry
      // the original identifier and never create a second attack.
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) remember(null)
      if (stillActive()) setError(formatCombatError(error))
    } finally {
      if (stillActive()) {
        if (completed) setSelectedTarget(null)
        if (needsRefresh) {
          try { await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: false }) }
          catch (error) { setError(formatCombatError(error)) }
        }
      }
      if (flight.current === operation) {
        processingRef.current = false
        setIsProcessing(false)
      }
    }
  }, [sessionId, playResult, playerId, selectedTarget, isRanged, nonLethal, selectedWeaponName, combat,
    isProcessing, canActThisTurn, isPlayerTurn, processingRef, setIsProcessing,
    setError, showDice, addLog, setTurnState, setCombat, setSelectedTarget,
    setSmitePrompt, setCombatOver, loadCombatSnapshot, classResources,
    useLuckyAttack, setUseLuckyAttack, useBardicAttack, setUseBardicAttack,
    setClassResources, setReactionPrompt, command, pendingAttack, serverPending, recoverPaidSweep, key, remember])

  return { handleAttack, onAttackManeuverResolved, attackNeedsRecovery: Boolean(command || pendingAttack),
    attackWaitingForSave: Boolean(pending?.pending_defense || pending?.pending_damage || pending?.pending_concentration || pending?.pending_retaliation || pending?.pending_riposte || pending?.pending_after_damage || pending?.pending_pushing || pending?.maneuver?.save_pending) }
}
