import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates } from '../utils/combat'
import { reactionFeatUsesSlot, resolveReactionPromptTargetId, selectedReactionFeatSource } from '../utils/combatReactionPrompt'
import { formatCombatError } from '../utils/combatErrors'
import { combatReactionStorageKey } from '../utils/combatReactionJournal'
import { spellReactionMetamagic } from '../utils/metamagic'
import { appendEndSaveLogs, buildCombatStateChangeSummary } from '../utils/combatLog'
import { useAutomaticCombatReaction } from './useAutomaticCombatReaction'

function readChoice(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

export function useCombatReactionFlow({ sessionId, userId, playerId, combat, reactionPrompt,
  isProcessing, processingRef, setIsProcessing, setError, setReactionPrompt,
  setPlayerSpellSlots, setTurnState, setClassResources, setCombat, setCombatOver,
  setLairActionPrompt, setLegendaryActionPrompt, loadCombatSnapshot, currentRevision, showDice, addLog,
  onAttackManeuverResolved, onSpellResolved }) {
  const reactorId = reactionPrompt?.reactor_character_id || playerId
  const combatId = combat?.combat_id
  const scope = useMemo(() => ({ key: combatReactionStorageKey(userId, sessionId, combatId) }),
    [userId, sessionId, combatId])
  const [retry, setRetry] = useState(null)
  const choice = retry?.scope === scope ? retry.choice : scope.key ? readChoice(scope.key) : null
  const activeContext = useRef(null)
  activeContext.current = { scope, reactorId, revision: combat?.combat_revision }
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const handleReaction = useCallback(async (type, targetId = null, characterId = null, option = {}) => {
    const isCurrentScope = () => mounted.current && activeContext.current.scope === scope
    const isCurrentReactor = () => isCurrentScope() && activeContext.current.reactorId === reactorId
    if (!isCurrentScope() || isProcessing || processingRef.current) return
    let current = choice
    if (!current) {
      const prompt = option.prompt || reactionPrompt || {}
      const pendingSpellId = option.pending_spell_id || prompt.pending_spell_id
      const pendingReactionId = option.pending_reaction_id || prompt.pending_reaction_id
      if (!pendingSpellId && !pendingReactionId) {
        setError('缺少反应触发事件，请刷新战斗状态')
        await loadCombatSnapshot?.({ throwOnError: false, scheduleAi: false })
        return
      }
      const absorbElementsSource = type === 'absorb_elements'
        ? selectedReactionFeatSource(option.absorb_elements_source) : null
      const featherFallSource = type === 'feather_fall'
        ? selectedReactionFeatSource(option.feather_fall_source) : null
      const hasSlot = reactionFeatUsesSlot(absorbElementsSource ?? featherFallSource) && type !== 'decline' && option.spell_slot_level != null
      current = { type, targetId: targetId || resolveReactionPromptTargetId(prompt),
        characterId: characterId || prompt.reactor_character_id || playerId, prompt,
        options: pendingSpellId ? { pendingSpellId } : {
          pendingReactionId, combatId: option.combat_id || prompt.combat_id || combat?.combat_id,
          ...(hasSlot ? { spellSlotLevel: option.spell_slot_level } : {}),
          ...(absorbElementsSource ? { absorbElementsSource } : {}),
          ...(type === 'absorb_elements' && option.absorb_elements_damage_type
            ? { absorbElementsDamageType: option.absorb_elements_damage_type } : {}),
          ...spellReactionMetamagic(type, option),
          ...(option.rebuke_source ? { rebukeSource: option.rebuke_source } : {}),
          ...(option.shield_source ? { shieldSource: option.shield_source } : {}),
          ...(featherFallSource ? { featherFallSource } : {}),
          ...(option.attack_maneuver != null ? { attackManeuver: option.attack_maneuver } : {}),
          ...(option.indomitable_die ? { indomitableDie: option.indomitable_die } : {}),
          ...(option.ready_spell_target_ids ? { readySpellTargetIds: [...option.ready_spell_target_ids] } : {}),
          ...(option.feather_fall_target_ids ? { featherFallTargetIds: [...option.feather_fall_target_ids] } : {}),
          ...(option.gwf_dice ? { gwfDice: option.gwf_dice } : {}),
          ...(option.maneuver_distance_ft != null ? { maneuverDistanceFt: option.maneuver_distance_ft } : {}),
          ...(option.maneuver_item_key ? { maneuverItemKey: option.maneuver_item_key } : {}),
          ...(option.maneuver_move_path != null ? { maneuverMovePath: option.maneuver_move_path } : {}),
          ...(option.maneuver_stand_up != null ? { maneuverStandUp: option.maneuver_stand_up } : {}),
          ...(option.evasive_footwork != null ? { evasiveFootwork: option.evasive_footwork } : {}),
          ...(option.automatic_reaction === true ? { automaticReaction: true } : {}),
        } }
    }
    const remember = value => {
      if (!isCurrentScope()) return
      if (scope.key) {
        try {
          if (value) sessionStorage.setItem(scope.key, JSON.stringify(value))
          else sessionStorage.removeItem(scope.key)
        } catch { /* Keep in-memory retry when storage is unavailable. */ }
      }
      setRetry({ scope, choice: value })
    }
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    remember(current)
    let succeeded = false
    let allowAi = false
    try {
      const result = await gameApi.useReaction(sessionId, current.type, current.targetId, current.characterId, current.options)
      remember(null)
      succeeded = true
      if (!isCurrentScope()) return
      onSpellResolved?.(result)
      // A snapshot or socket update can already show a later reaction to the same actor.
      const latestRevision = Math.max(activeContext.current.revision ?? 0, currentRevision?.('combat') ?? 0)
      if (Number.isInteger(result.combat_revision) && result.combat_revision < latestRevision) return
      if (!isCurrentReactor()) return
      if (result.attack_maneuver_resolved || (result.weapon_dice_choice && !result.pending_save && !result.pending_damage)) {
        onAttackManeuverResolved?.(result)
      }
      setReactionPrompt(result.reaction_prompt || null)
      const controlSave = result.reaction_effect?.type === 'condition_damage_save_choice' ? result.reaction_effect.save : null
      const reroll = current.type === 'indomitable' ? controlSave?.indomitable : null
      if (result.dice_roll) showDice({ ...result.dice_roll, source: 'server' })
      else if (reroll?.rolled_result != null) showDice({ source: 'server', faces: 20, result: reroll.rolled_result,
        rolls: [reroll.rolled_result], count: 1, label: '不屈：受伤豁免' })
      if (result.reaction_effect?.evasive_footwork) {
        const die = result.reaction_effect.evasive_footwork
        showDice({ source: 'server', faces: die.faces, result: die.total, rolls: die.rolls,
          count: 1, label: '闪避步法：本次移动护甲加值' })
      }
      const counterCheck = current.type === 'bardic_counterspell_check'
        ? result.counterspell_check || result.dice_result?.counterspell_events?.find(
          event => event.kind === 'resolved' && event.caster_id === current.characterId && event.bardic_inspiration)
        : null
      const bardic = counterCheck?.bardic_inspiration || result.target_state?.save?.bardic_inspiration
        || result.reaction_effect?.bardic_inspiration || (current.type === 'bardic_spell_save' ? controlSave?.bardic_inspiration : null)
      if (bardic?.roll != null) showDice({ source: 'server', faces: Number(bardic.die.slice(1)),
        result: bardic.roll, rolls: [bardic.roll], count: 1, label: 'Bardic Inspiration' })
      if (!appendEndSaveLogs(addLog, result) && result.narration) addLog({
        ...(result.log_id ? { id: result.log_id } : {}), role: result.log_role || 'player', content: result.narration, log_type: 'combat',
        reaction_effect: result.reaction_effect,
        dice_result: result.dice_result || result.log_dice_result || (result.reaction_effect ? {
          type: 'reaction', reaction_type: result.reaction_type || current.type, ...result.reaction_effect,
        } : null),
        state_changes: buildCombatStateChangeSummary(result, {
          targetName: result.target_state?.target_name || result.target_name || current.characterId,
          includeReactionRules: false,
        }) })
      const bardicChoice = Boolean(current.options.pendingSpellId)
      if (result.remaining_slots && !bardicChoice) setPlayerSpellSlots(result.remaining_slots)
      if (result.turn_state) setTurnState(result.turn_state)
      const resources = result.reaction_effect?.class_resources || result.actor_state?.class_resources
        || result.target_state?.class_resources || result.class_resources
      if (resources) setClassResources?.(resources)
      setCombat(prev => applyActionResultEntityStates(prev, result))
      if (result.combat_over) setCombatOver(result.outcome)
      if (result.lair_action_prompt) {
        setLairActionPrompt?.(result.lair_action_prompt)
        setLegendaryActionPrompt?.(null)
      } else if (result.legendary_action_prompt) setLegendaryActionPrompt?.(result.legendary_action_prompt)
      allowAi = !bardicChoice && !result.pending_save && !result.pending_movement && !result.reaction_prompt
        && !result.awaiting_attack && !result.awaiting_reaction
        && (result.ai_turn_resumable || (!result.attack_maneuver_resolved && !result.attack_save_resolved && !result.attack_roll_resumed))
        && !result.combat_over && !result.lair_action_prompt && !result.legendary_action_prompt
    } catch (error) {
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) remember(null)
      if (isCurrentReactor()) setError(formatCombatError(error))
    } finally {
      processingRef.current = false
      if (mounted.current) setIsProcessing(false)
      if (isCurrentReactor()) {
        try { await loadCombatSnapshot?.({ throwOnError: true, scheduleAi: succeeded && allowAi }) }
        catch (error) { if (isCurrentReactor()) setError(formatCombatError(error)) }
      }
    }
  }, [scope, reactorId, choice, reactionPrompt, sessionId, playerId, combat, isProcessing, processingRef,
    setIsProcessing, setError, setReactionPrompt, setPlayerSpellSlots, setTurnState,
    setClassResources, setCombat, setCombatOver, setLairActionPrompt, setLegendaryActionPrompt,
    loadCombatSnapshot, currentRevision, showDice, addLog, onAttackManeuverResolved, onSpellResolved])
  const handleCancelReaction = useCallback(prompt => handleReaction('decline',
    resolveReactionPromptTargetId(prompt), prompt?.reactor_character_id, { ...prompt, prompt }), [handleReaction])
  useAutomaticCombatReaction({ sessionId, combatId: combat?.combat_id, reactionPrompt,
    choice, handleReaction, isProcessing, processingRef })
  return { handleReaction, handleCancelReaction, reactionRetryPending: Boolean(choice),
    reactionRecoveryPrompt: choice?.prompt,
    reactionNeedsRecovery: Boolean(choice || reactionPrompt) }
}
