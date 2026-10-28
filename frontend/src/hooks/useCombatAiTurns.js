import { useCombatAudio } from '../audio/useCombatAudio'
import { useCallback } from 'react'
import { gameApi } from '../api/client'
import { applyActionResultEntityStates, getCombatTurnToken, getPlayerTurnState } from '../utils/combat'
import { resolveCombatReactionPrompt } from '../utils/combatSession'
import { buildAiTurnDiceResult } from '../utils/combatAiTurnLogs'
import { buildCombatResultImpactSummary, buildCombatStateChangeSummary } from '../utils/combatLog'

const AI_TURN_LIMIT = 20

export function useCombatAiTurns({
  sessionId,
  isMultiplayer = false,
  playerId,
  processingRef,
  setIsProcessing,
  setCombat,
  setTurnState,
  setReactionPrompt,
  setLairActionPrompt,
  setLegendaryActionPrompt,
  setCombatOver,
  addLog,
  showDice,
  loadCombatSnapshot,
  isSyncBlocked = () => false,
  canDriveAiTurnsNow = () => true,
}) {
  const playResult = useCombatAudio(sessionId, isMultiplayer)
  const triggerAiTurn = useCallback(async () => {
    if (processingRef.current || isSyncBlocked() || !canDriveAiTurnsNow()) return
    processingRef.current = true
    setIsProcessing(true)

    try {
      let aiTurnCount = 0
      let lastTurnIndex = -1

      while (aiTurnCount < AI_TURN_LIMIT) {
        aiTurnCount++

        if (isSyncBlocked() || !canDriveAiTurnsNow()) break

        let fresh
        try {
          const snapshot = await loadCombatSnapshot?.({
            throwOnError: true,
            scheduleAi: false,
          })
          fresh = snapshot?.combat || null
        } catch {
          break
        }

        if (!fresh || isSyncBlocked() || !canDriveAiTurnsNow()) break

        const playerTurnState = getPlayerTurnState(fresh, playerId)
        const pendingReaction = resolveCombatReactionPrompt({
          turnState: playerTurnState,
          playerId,
          reactionPrompt: fresh.reaction_prompt,
          playerCanReact: fresh.player_can_react,
        })
        if (pendingReaction) {
          setTurnState(playerTurnState)
          setReactionPrompt(pendingReaction)
          break
        }
        setReactionPrompt(null)
        if (fresh.reaction_pending) break

        if (fresh.current_turn_index === lastTurnIndex) {
          console.warn('AI turn index not advancing, breaking loop')
          break
        }
        lastTurnIndex = fresh.current_turn_index

        const currentEntry = fresh.turn_order?.[fresh.current_turn_index]
        if (!currentEntry || currentEntry.is_player) {
          if (currentEntry?.is_player) {
            setTurnState(getPlayerTurnState(fresh, currentEntry.character_id))
          }
          break
        }

        let result
        try {
          if (isSyncBlocked() || !canDriveAiTurnsNow()) break
          const turnToken = getCombatTurnToken(fresh)
          result = await gameApi.aiTurn(sessionId, turnToken, fresh.combat_id)
        } catch (e) {
          if ((e.message || '').includes('AI turn token is stale')) {
            break
          }
          addLog({ role: 'system', content: `AI行动错误: ${e.message}`, log_type: 'system' })
          break
        }

        playResult(result, { eventId: `${sessionId}:ai:${fresh.combat_id}:${getCombatTurnToken(fresh)}` })

        if (result.concentration_check?.d20) {
          showDice({
            faces: 20,
            result: result.concentration_check.d20,
            label: `CON豁免 DC${result.concentration_check.dc || 10}`,
          })
        }

        setCombat(prev => {
          if (!prev) return prev
          const updated = applyActionResultEntityStates(prev, result)
          return {
            ...updated,
            current_turn_index: result.next_turn_index,
            round_number: result.round_number,
            ...(result.entity_positions ? { entity_positions: result.entity_positions } : {}),
          }
        })

        const impactSummary = buildCombatResultImpactSummary(result)
        addLog({
          role: result.actor_id?.startsWith('enemy') ? 'enemy' : `companion_${result.actor_name}`,
          content: result.narration,
          log_type: 'combat',
          dice_result: result.attack_result?.d20 || result.war_magic_attack
            ? buildAiTurnDiceResult(result)
            : null,
          ...(impactSummary.length > 0 ? { impact_summary: impactSummary } : {}),
          state_changes: buildCombatStateChangeSummary(result),
        })

        const resultReactionPrompt = resolveCombatReactionPrompt({
          playerId,
          reactionPrompt: result.reaction_prompt,
          playerCanReact: result.player_can_react,
        })
        if (resultReactionPrompt) {
          setReactionPrompt(resultReactionPrompt)
          processingRef.current = false
          setIsProcessing(false)
          break
        }

        if (result.lair_action_prompt) {
          setLairActionPrompt?.(result.lair_action_prompt)
          setLegendaryActionPrompt?.(null)
          break
        }

        if (result.legendary_action_prompt) {
          setLegendaryActionPrompt?.(result.legendary_action_prompt)
          break
        }

        if (result.combat_over) {
          setCombatOver(result.outcome)
          break
        }

        await new Promise(r => setTimeout(r, 600))
      }
    } finally {
      processingRef.current = false
      setIsProcessing(false)
    }
  }, [
    addLog,
    canDriveAiTurnsNow,
    isSyncBlocked,
    loadCombatSnapshot,
    processingRef,
    playerId,
    sessionId,
    playResult,
    setCombat,
    setCombatOver,
    setIsProcessing,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    setReactionPrompt,
    setTurnState,
    showDice,
  ])

  return { triggerAiTurn }
}
