/**
 * useAdventureActions — Adventure 页面里与"玩家操作"有关的一组 async handler。
 *
 * 原位：Adventure.jsx 中的
 *   - refreshCharacters
 *   - handleAction
 *   - handleDiceRoll
 *   - handleRest
 *   - handleGenerateJournal
 *   - handlePrepareSpells
 *   - handleCheckpoint
 *
 * 抽出后，Adventure 只负责把 state/setter 传进来并把返回的 handler 塞回现有子组件。
 */
import { isCounterspellCheck, reactionFeatUsesSlot, selectedReactionFeatSource } from '../utils/combatReactionPrompt'
import { useCallback, useRef, useState } from 'react'
import { useRestCommands } from './useRestCommands'
import { gameApi, charactersApi } from '../api/client'
import { formatAdventureDiceLog } from '../utils/adventureDiceLog'
import { formatRestElapsed } from '../utils/restAvailability'
import { spellReactionMetamagic } from '../utils/metamagic'

function readReactionChoice(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

function createActionIdempotencyKey(sessionId) {
  const random = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`
  return `${sessionId}:${random}`
}

function formatSlotSummary(slots) {
  if (!slots || Object.keys(slots).length === 0) return ''
  return `法术位 ${Object.entries(slots).map(([level, count]) => `${level}+${count}`).join('/')}`
}

function formatRestCharacterSummary(character, restType) {
  const parts = [
    `${character.name} HP+${character.hp_recovered} → ${character.hp_current}${character.hp_max ? `/${character.hp_max}` : ''}`,
  ]
  if (character.ineligible_reason) parts.push(character.ineligible_reason)
  if (character.weapon_bond) parts.push(`${character.weapon_bond.status === 'completed' ? '武器绑定已完成' : '武器绑定未完成'}：${character.weapon_bond.name}`)
  if (character.pact_tome_replacement) parts.push(character.pact_tome_replacement.status === 'completed' ? '影之书已重造，旧书已销毁' : '影之书重造未完成')
  if (restType === 'short') {
    if (character.ordinary_healing_blocked) {
      parts.push('普通治疗无法复活')
    } else if (character.hit_dice_spent) {
      const con = character.con_mod || 0
      const conText = con >= 0 ? `+${con}` : `${con}`
      parts.push(`生命骰 ${character.hit_die_roll}${conText}`)
    } else if (character.no_healing_needed) {
      parts.push('满血未消耗生命骰')
    } else if (character.no_hit_dice) {
      parts.push('无可用生命骰')
    }
  }
  if (restType === 'long' && character.hit_dice_restored) {
    parts.push(`生命骰+${character.hit_dice_restored}`)
  }
  if (restType === 'long' && character.ordinary_healing_blocked) {
    parts.push('普通休息无法复活')
  }
  if (character.hit_dice_remaining != null && character.hit_dice_total != null) {
    parts.push(`剩余 ${character.hit_dice_remaining}/${character.hit_dice_total}`)
  }
  const slotSummary = formatSlotSummary(character.slots_restored)
  if (slotSummary) parts.push(slotSummary)
  if (character.exhaustion_level_before != null && character.exhaustion_level_after != null
    && character.exhaustion_level_before !== character.exhaustion_level_after) {
    parts.push(`力竭 ${character.exhaustion_level_before}→${character.exhaustion_level_after}`)
  }
  if (character.conditions_removed?.length) {
    parts.push(`移除 ${character.conditions_removed.join('/')}`)
  }
  if (character.death_saves_reset) {
    parts.push('重置濒死豁免')
  }
  return parts.join('，')
}

export function formatRestSummary(result, restType) {
  const summaries = result.characters?.map(c => formatRestCharacterSummary(c, restType)).filter(Boolean) || []
  return summaries.length ? summaries.join(' | ') : '没有角色状态变化'
}

export function useAdventureActions({
  sessionId,
  playerId,
  userId,
  sessionRevision,
  actorId = null,
  isLoading,
  input,
  inputRef,
  companions,
  navigate,
  addLog,
  setChoices,
  setError,
  setInput,
  setIsLoading,
  setJournalLoading,
  setJournalText,
  setPendingExplorationReaction,
  setPendingCheck,
  setPlayer,
  setPrepareOpen,
  setRestOpen,
  loadSession,
  buildDialogueQueue,
  enterDialogueStage,
  beginStreamCue,
  pushStreamNarrative,
  finalizeStream,
  abortStream,
  rollPending,
  onRestResult,
  actionBlockedReason = '',
  actorBlockedReason = '',
}) {
  const onRestCommandResult = useCallback((result, command) => {
    onRestResult?.(result)
    if (command.kind === 'hit_die') {
      addLog('system', formatRestCharacterSummary(result.characters[0], 'short'), 'dice')
      return
    }
    const summary = formatRestSummary(result, command.restType)
    const message = result.status === 'awaiting_consent' ? '休息提议已提交，等待其他角色控制者确认。'
      : result.status === 'cancelled' ? '队伍休息提议已取消。'
        : result.interrupted ? `休息被打断，经过 ${formatRestElapsed(result) || '0 分钟'}，未获得恢复。${result.interruption_reason || ''} ${summary}`
          : `🌙 完成${command.restType === 'long' ? '长休' : '短休'}。${summary}`
    addLog('system', message, 'system')
  }, [addLog, onRestResult])
  const restCommands = useRestCommands({ sessionId, userId, revision: sessionRevision, isLoading,
    blockedReason: actionBlockedReason, setError, setIsLoading, setRestOpen, loadSession, onResult: onRestCommandResult })
  const actionSubmissionBlockedReason = actionBlockedReason
    || (restCommands.restCommandPending ? '请先确认上次休息或生命骰操作的结果。' : '')
    || actorBlockedReason
  const reactionBusy = useRef(false)
  const reactionKey = `exploration-reaction:${sessionId}:${playerId || ''}`
  const [reactionRetryState, setReactionRetryState] = useState(null)
  const reactionRetry = reactionRetryState?.key === reactionKey ? reactionRetryState.choice : readReactionChoice(reactionKey)
  const refreshCharacters = useCallback(async () => {
    try {
      return await loadSession?.()
    } catch {
      // Keep the current character snapshot if refresh fails.
      return null
    }
  }, [loadSession])

  const handleAction = useCallback(async (overrideText, options = {}) => {
    const text = (overrideText ?? input).trim()
    if (!text || isLoading) return
    if (actionSubmissionBlockedReason) {
      setError(actionSubmissionBlockedReason)
      inputRef.current?.focus()
      return
    }
    setInput('')
    setError('')
    setIsLoading(true)
    addLog('player', text, 'narrative')
    try {
      const command = {
        session_id: sessionId,
        ...(!options.resolutionId && actorId ? { character_id: actorId } : {}),
        action_text: text,
        action_source: options.actionSource || 'human_input',
        idempotency_key: options.idempotencyKey || createActionIdempotencyKey(sessionId),
        ...(options.resolutionId ? { resolution_id: options.resolutionId } : {}),
      }
      const resp = beginStreamCue && pushStreamNarrative
        ? await gameApi.action(command, {
          onStageCue: beginStreamCue,
          onNarrativeBeat: beat => pushStreamNarrative(beat.narrative_so_far,
            text => buildDialogueQueue(text, '', companions)),
        })
        : await gameApi.action(command)

      if (resp.retryable) {
        abortStream?.()
        if (!options.resolutionId) setInput(text)
        // The persisted recovery card owns this failure. Keep technical/model
        // output out of the story and retain the check/choices for continuation.
        return
      }

      setPendingCheck(null)
      setChoices([])
      const queue = buildDialogueQueue(resp.narrative, resp.companion_reactions, companions)
      if (resp.visibility && Array.isArray(queue)) {
        queue.forEach(seg => {
          if (seg?.role === 'dm') seg.visibility = resp.visibility
        })
      }
      if (resp.table_reason && Array.isArray(queue)) {
        queue.forEach(seg => {
          if (seg?.role === 'dm') seg.table_reason = resp.table_reason
        })
      }
      if (resp.table_decision && Array.isArray(queue)) {
        queue.forEach(seg => {
          if (seg?.role === 'dm') seg.table_decision = resp.table_decision
        })
      }

      if (resp.dice_display?.length) {
        for (const d of resp.dice_display) {
          addLog(
            'dice',
            `${d.label || '骰子'}：${d.raw}${d.modifier ? ` + ${d.modifier}` : ''} = ${d.total}${d.against ? ` vs ${d.against}` : ''} ${d.outcome ? `→ ${d.outcome}` : ''}`,
            'dice',
            { dice_result: d },
          )
        }
      }

      if (resp.exploration_reaction_prompt) {
        setPendingExplorationReaction?.(resp.exploration_reaction_prompt)
      } else {
        setPendingExplorationReaction?.(null)
      }
      if (resp.needs_check?.required) setPendingCheck(resp.needs_check)
      if (resp.player_choices?.length) setChoices(resp.player_choices)

      if (finalizeStream) finalizeStream(queue, resp.narrative)
      else if (queue.length > 0) enterDialogueStage(queue)

      if (resp.combat_triggered) {
        addLog('system', '⚔ 战斗开始！', 'system')
        await refreshCharacters()
        setTimeout(() => navigate(`/combat/${sessionId}`), 1800)
        return
      }
      if (resp.combat_ended) {
        addLog('system', resp.combat_end_result === 'victory' ? '🏆 战斗胜利！' : '💀 全灭...', 'system')
      }
      if (resp.type !== 'parse_error') await refreshCharacters()
    } catch (e) {
      abortStream?.()
      if (!options.resolutionId) setInput(text)
      const message = /Network Error|timeout|Failed to fetch/i.test(e.message)
        ? '连接中断或等待超时，原行动已保留。正在核对后台结果，请勿重复发送。'
        : e.message
      setError(message)
      addLog('system', `⚠ 行动回应未确认: ${message}`, 'system')
    } finally {
      setIsLoading(false)
      inputRef.current?.focus()
    }
  }, [
    addLog,
    abortStream,
    actionSubmissionBlockedReason,
    actorId,
    beginStreamCue,
    buildDialogueQueue,
    companions,
    enterDialogueStage,
    finalizeStream,
    pushStreamNarrative,
    isLoading,
    input,
    inputRef,
    navigate,
    refreshCharacters,
    sessionId,
    setChoices,
    setError,
    setInput,
    setIsLoading,
    setPendingCheck,
    setPendingExplorationReaction,
  ])

  const handleExplorationReaction = useCallback(async (reactionType, prompt, option = {}) => {
    if ((!prompt && !reactionRetry) || isLoading || reactionBusy.current) return
    if (actionBlockedReason) {
      setError(actionBlockedReason)
      inputRef.current?.focus()
      return
    }
    setError('')
    setIsLoading(true)
    reactionBusy.current = true
    const shieldSource = reactionType === 'shield' && option.shield_source === 'magic_initiate' ? option.shield_source : null
    const absorbElementsSource = reactionType === 'absorb_elements'
      ? selectedReactionFeatSource(option.absorb_elements_source) : null
    const featherFallSource = reactionType === 'feather_fall'
      ? selectedReactionFeatSource(option.feather_fall_source) : null
    const hasSlot = !shieldSource && reactionFeatUsesSlot(absorbElementsSource ?? featherFallSource) && reactionType !== 'decline'
      && option.spell_slot_level != null
    const options = {
      ...(option.indomitable_die ? { indomitableDie: option.indomitable_die } : {}),
      ...(hasSlot ? { spellSlotLevel: option.spell_slot_level } : {}),
      ...(shieldSource ? { shieldSource } : {}),
      ...(absorbElementsSource ? { absorbElementsSource } : {}),
      ...spellReactionMetamagic(reactionType, option),
      ...(featherFallSource ? { featherFallSource } : {}),
      ...(option.target_ids ? { targetIds: [...option.target_ids] } : {}),
      ...(isCounterspellCheck(prompt?.type) ? { targetId: prompt.target_id } : {}),
    }
    const current = reactionRetry || { reactionType, prompt, options: Object.keys(options).length ? options : null }
    const remember = choice => {
      try {
        if (choice) sessionStorage.setItem(reactionKey, JSON.stringify(choice))
        else sessionStorage.removeItem(reactionKey)
      } catch { /* Keep the original command in memory if storage is unavailable. */ }
      setReactionRetryState({ key: reactionKey, choice })
    }
    remember(current)
    try {
      const result = await gameApi.useExplorationReaction(
        sessionId,
        current.reactionType,
        current.prompt.reactor_character_id,
        current.prompt.id,
        ...(current.options ? [current.options] : []),
      )
      remember(null)
      setPendingExplorationReaction?.(result.exploration_reaction_prompt || null)

      if (result.dice_display?.length) {
        for (const d of result.dice_display) {
          addLog(
            'dice',
            formatAdventureDiceLog(d),
            'dice',
            { dice_result: d },
          )
        }
      }

      const queue = buildDialogueQueue(result.narrative, result.companion_reactions, companions)
      if (queue.length > 0) enterDialogueStage(queue)
      await refreshCharacters()
    } catch (e) {
      if ([400, 401, 403, 404, 409, 422].includes(e.status)) remember(null)
      await refreshCharacters()
      setError(e.message)
      addLog('system', `Reaction failed: ${e.message}`, 'system')
    } finally {
      reactionBusy.current = false
      setIsLoading(false)
      inputRef.current?.focus()
    }
  }, [
    actionBlockedReason,
    addLog,
    buildDialogueQueue,
    companions,
    enterDialogueStage,
    inputRef,
    isLoading,
    refreshCharacters,
    sessionId,
    setError,
    setIsLoading,
    setPendingExplorationReaction,
    reactionRetry,
    reactionKey,
  ])

  const handleDiceRoll = useCallback(async () => {
    if (actionSubmissionBlockedReason) {
      setError(actionSubmissionBlockedReason)
      inputRef.current?.focus()
      return
    }
    const autoMsg = await rollPending()
    if (autoMsg) {
      setTimeout(() => handleAction(autoMsg.actionText, {
        actionSource: 'system_action', resolutionId: autoMsg.resolutionId,
        idempotencyKey: `check-${autoMsg.resolutionId}`,
      }), 800)
    }
    inputRef.current?.focus()
  }, [actionSubmissionBlockedReason, handleAction, inputRef, rollPending, setError])

  const handleGenerateJournal = useCallback(async () => {
    if (actionBlockedReason) {
      setError(actionBlockedReason)
      setJournalText(prev => prev || '房间正在重新同步，恢复后可重新生成日志。')
      return
    }
    setJournalLoading(true)
    setJournalText('')
    try {
      setJournalText((await gameApi.generateJournal(sessionId)).journal || '（生成失败）')
    } catch (e) {
      setJournalText(`失败：${e.message}`)
    } finally {
      setJournalLoading(false)
    }
  }, [actionBlockedReason, sessionId, setError, setJournalLoading, setJournalText])

  const handlePrepareSpells = useCallback(async (prepared) => {
    if (actionBlockedReason) {
      setError(actionBlockedReason)
      return
    }
    try {
      const result = await charactersApi.prepareSpells(playerId, prepared)
      setPlayer(prev => result?.character_snapshot || ({ ...prev, prepared_spells: prepared }))
      await loadSession?.()
      if (result?.pending_activity) {
        addLog('system', result.narration || '备法进度已保存，等待同伴施法结算。', 'system')
        return
      }
      addLog('system', result?.status === 'interrupted'
          ? (result.narration || `备法中断，保留原列表；经过 ${result.elapsed_seconds ?? (result.elapsed_minutes || 0) * 60} 秒游戏时间。`)
        : `📖 已备法术更新（${result?.prepared_spells?.length ?? prepared.length} 个），经过 ${result?.elapsed_minutes || 0} 分钟。`, 'system')
      setPrepareOpen(false)
    } catch (e) {
      addLog('system', `备法失败：${e.message}`, 'system')
    }
  }, [actionBlockedReason, addLog, loadSession, playerId, setError, setPlayer, setPrepareOpen])

  const handleCheckpoint = useCallback(async () => {
    if (actionBlockedReason) {
      setError(actionBlockedReason)
      throw new Error(actionBlockedReason)
    }
    try {
      const result = await gameApi.saveCheckpoint(sessionId)
      if (result?.ok === false) {
        addLog('system', `存档未更新：${result.message || '没有可以存档的内容'}`, 'system')
        return result
      }
      addLog('system', '💾 战役进度已保存', 'system')
      return result
    } catch (e) {
      addLog('system', `保存失败：${e.message}`, 'system')
      throw e
    }
  }, [actionBlockedReason, addLog, sessionId, setError])

  return {
    refreshCharacters,
    handleAction,
    handleDiceRoll,
    ...restCommands,
    handleGenerateJournal,
    handlePrepareSpells,
    handleCheckpoint,
    handleExplorationReaction,
    explorationReactionRetry: reactionRetry ? { ...reactionRetry.prompt, retry_pending: true } : null,
  }
}
