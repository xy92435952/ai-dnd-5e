import { useCallback, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { formatCombatError } from '../utils/combatErrors'
import { buildCombatStateChangeSummary } from '../utils/combatLog'

function readChoice(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) } catch { return null }
}

export function useCombatBossFlow({ sessionId, combat, legendaryActionPrompt, lairActionPrompt,
  isProcessing, processingRef, setIsProcessing, setError, setLegendaryActionPrompt,
  setLairActionPrompt, setCombatOver, loadCombat, restoreReactionPromptFromSnapshot,
  continueAfterLegendaryWindow, canDriveAiTurnsNow, addLog }) {
  const key = `combat-boss:${sessionId}:${combat?.combat_id}`
  const [retry, setRetry] = useState(null)
  const activeKey = useRef(key)
  activeKey.current = key
  const choice = retry?.key === key ? retry.choice : readChoice(key)
  const handleChoice = useCallback(async (kind, skip, actorId, actionId, targetId) => {
    if (isProcessing || processingRef.current || !canDriveAiTurnsNow()) return
    let current = choice
    if (!current) {
      const prompt = kind === 'lair' ? lairActionPrompt : legendaryActionPrompt
      if (!combat?.combat_id || !prompt?.window_id) {
        setError('动作窗口尚未同步，请刷新战斗状态后再操作。')
        return
      }
      current = { kind, skip, actorId, actionId, targetId, prompt,
        context: { combat_id: combat.combat_id, window_id: prompt.window_id } }
    }
    const remember = value => {
      try {
        if (value) sessionStorage.setItem(key, JSON.stringify(value))
        else sessionStorage.removeItem(key)
      } catch { /* In-memory recovery remains available if storage is disabled. */ }
      if (activeKey.current === key) setRetry({ key, choice: value })
    }
    processingRef.current = true
    setIsProcessing(true)
    setError('')
    remember(current)
    try {
      const performAction = current.kind === 'lair' ? gameApi.useLairAction : gameApi.useLegendaryAction
      const skipAction = current.kind === 'lair' ? gameApi.skipLairAction : gameApi.skipLegendaryAction
      const result = current.skip
        ? await skipAction(sessionId, current.context)
        : await performAction(sessionId, current.actorId, current.actionId, current.targetId, current.context)
      if (activeKey.current !== key) return
      if (!current.skip && !current.logged) {
        addLog({ role: 'system', content: result.narration || result.log_msg,
          log_type: 'combat', dice_result: result.dice_result || result[`${current.kind}_action`] || null,
          state_changes: buildCombatStateChangeSummary(result) })
        current = { ...current, logged: true }
        remember(current)
      }
      if (result.combat_over) {
        remember(null)
        setLegendaryActionPrompt(null)
        setLairActionPrompt(null)
        setCombatOver(result.outcome)
        return
      }
      // A receipt can describe an older state. Always refresh before applying
      // turn state or continuing, rather than replaying old HP over a newer view.
      const refreshed = await loadCombat({ throwOnError: true, scheduleAi: false })
      if (!refreshed) throw new Error('尚未确认最新战斗状态，请重试确认。')
      if (activeKey.current !== key) return
      remember(null)
      const fresh = refreshed.combat
      // The loader owns the current prompts: a newer window must survive a retry.
      setLegendaryActionPrompt(fresh?.legendary_action_prompt || null)
      setLairActionPrompt(fresh?.lair_action_prompt || null)
      if (fresh && !restoreReactionPromptFromSnapshot(fresh)) continueAfterLegendaryWindow(fresh)
    } catch (error) {
      const status = error.response?.status ?? error.status
      if (status >= 400 && status < 500 && status !== 408 && status !== 429) remember(null)
      if (activeKey.current === key) {
        setError(formatCombatError(error))
        if (status >= 400 && status < 500 && status !== 408 && status !== 429) {
          try { await loadCombat({ throwOnError: true, scheduleAi: false }) }
          catch (refreshError) { setError(formatCombatError(refreshError)) }
        }
      }
    } finally {
      processingRef.current = false
      if (activeKey.current === key) setIsProcessing(false)
    }
  }, [key, choice, combat, sessionId, legendaryActionPrompt, lairActionPrompt,
    isProcessing, processingRef, setIsProcessing, setError, setLegendaryActionPrompt,
    setLairActionPrompt, setCombatOver, loadCombat, restoreReactionPromptFromSnapshot,
    continueAfterLegendaryWindow, canDriveAiTurnsNow, addLog])
  return {
    handleLegendaryAction: useCallback((...args) => handleChoice('legendary', false, ...args), [handleChoice]),
    handleSkipLegendaryAction: useCallback(() => handleChoice('legendary', true), [handleChoice]),
    handleLairAction: useCallback((...args) => handleChoice('lair', false, ...args), [handleChoice]),
    handleSkipLairAction: useCallback(() => handleChoice('lair', true), [handleChoice]),
    bossRecoveryKind: choice?.kind,
    bossRecoveryPrompt: choice ? { ...choice.prompt, retry_pending: true,
      retry_label: choice.skip ? '重试确认跳过' : '重试确认动作' } : null,
    bossNeedsRecovery: Boolean(choice),
  }
}
