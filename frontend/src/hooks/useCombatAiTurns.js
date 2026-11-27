import { useCombatAudio } from '../audio/useCombatAudio'
import { useCallback } from 'react'
import { gameApi } from '../api/client'
import { aiTurnCommands } from '../api/aiTurnCommands'
import { getCombatTurnToken, getPlayerTurnState } from '../utils/combat'
import { resolveCombatReactionPrompt, selectCombatCharacter } from '../utils/combatSession'
import { buildAiTurnDiceResult } from '../utils/combatAiTurnLogs'
import { buildCombatResultImpactSummary, buildCombatStateChangeSummary } from '../utils/combatLog'

const AI_TURN_LIMIT = 20

function getSnapshotReaction({ combat, session }, playerId) {
  const viewerId = session ? selectCombatCharacter(combat, session)?.id : playerId
  const turnState = getPlayerTurnState(combat, viewerId)
  const prompt = resolveCombatReactionPrompt({
    turnState,
    playerId: viewerId,
    reactionPrompt: combat.reaction_prompt,
    playerCanReact: combat.player_can_react,
  })
  return { turnState, prompt }
}

function hasDecisionWindow(combat) {
  return combat.reaction_pending || combat.lair_action_prompt || combat.legendary_action_prompt
}

function receiptDecisionId(result) {
  const id = result.reaction_prompt?.pending_reaction_id || result.reaction_prompt?.pending_spell_id
    || result.lair_action_prompt?.window_id || result.legendary_action_prompt?.window_id
  if (id) return id
  const wasWaiting = result.reaction_prompt || result.awaiting_reaction || result.pending_save || result.pending_defense
    || result.pending_counterspell || result.pending_movement || hasDecisionWindow(result)
  return wasWaiting ? 'unidentified' : null
}

export function useCombatAiTurns({
  sessionId,
  userId,
  isMultiplayer = false,
  playerId,
  processingRef,
  setIsProcessing,
  setTurnState,
  setReactionPrompt,
  setCombatOver,
  addLog,
  showDice,
  loadCombatSnapshot,
  onCombatEnded,
  isSyncBlocked = () => false,
  canDriveAiTurnsNow = () => true,
}) {
  const playResult = useCombatAudio(sessionId, isMultiplayer)
  const triggerAiTurn = useCallback(async () => {
    if (processingRef.current || isSyncBlocked() || !canDriveAiTurnsNow() || aiTurnCommands.pending(sessionId, userId)) return
    processingRef.current = true
    setIsProcessing(true)

    try {
      let aiTurnCount = 0
      let lastTurn = null
      const resumedDecisions = new Set()

      while (aiTurnCount < AI_TURN_LIMIT) {
        aiTurnCount++

        if (isSyncBlocked() || !canDriveAiTurnsNow()) break

        let snapshot
        try {
          snapshot = await loadCombatSnapshot?.({
            throwOnError: true,
            scheduleAi: false,
          })
        } catch {
          break
        }

        const fresh = snapshot?.combat
        if (!fresh || isSyncBlocked() || !canDriveAiTurnsNow()) break

        const { turnState, prompt } = getSnapshotReaction(snapshot, playerId)
        setReactionPrompt(prompt)
        if (prompt) {
          setTurnState(turnState)
          break
        }
        if (hasDecisionWindow(fresh)) break

        const currentEntry = fresh.turn_order?.[fresh.current_turn_index]
        if (!currentEntry || currentEntry.is_player) {
          if (currentEntry?.is_player) {
            setTurnState(getPlayerTurnState(fresh, currentEntry.character_id))
          }
          break
        }

        const turnToken = getCombatTurnToken(fresh)
        const turn = `${fresh.combat_id}:${turnToken}`
        if (turn === lastTurn) {
          console.warn('AI turn token not advancing, breaking loop')
          break
        }
        lastTurn = turn

        let result, confirmedSnapshot
        try {
          if (isSyncBlocked() || !canDriveAiTurnsNow()) break
          const confirmed = await aiTurnCommands.run(sessionId, userId,
            { combat_id: fresh.combat_id, expected_turn_token: turnToken },
            body => gameApi.aiTurn(sessionId, body.expected_turn_token, body.combat_id),
            () => loadCombatSnapshot({ throwOnError: true, scheduleAi: false, fresh: true }))
          result = confirmed.result
          confirmedSnapshot = confirmed.snapshot
        } catch (e) {
          if ((e.message || '').includes('AI turn token is stale')) {
            break
          }
          addLog({ role: 'system', content: `AI行动错误: ${e.message}`, log_type: 'system' })
          break
        }

        playResult(result, { eventId: `${sessionId}:ai:${turn}` })

        if (result.concentration_check?.d20) {
          showDice({
            faces: 20,
            result: result.concentration_check.d20,
            label: `CON豁免 DC${result.concentration_check.dc || 10}`,
          })
        }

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

        const current = confirmedSnapshot.combat
        if (!current) {
          if (result.combat_over) {
            setCombatOver(result.outcome)
            onCombatEnded?.(result.outcome)
          }
          break
        }
        if (current.combat_id !== fresh.combat_id) continue
        // The confirmed load already presented any live decisions. The receipt
        // may describe a window another operator has since answered.
        if (hasDecisionWindow(current) || getSnapshotReaction(confirmedSnapshot, playerId).prompt) break
        const decisionId = receiptDecisionId(result)
        const decision = `${turn}:${decisionId}`
        if (decisionId && getCombatTurnToken(current) === turnToken && !resumedDecisions.has(decision)) {
          // Resume once after each closed window. A repeated receipt must not spin the loop.
          lastTurn = null
          resumedDecisions.add(decision)
        }

        if (current.round_number !== result.round_number || current.current_turn_index !== result.next_turn_index) continue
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
    onCombatEnded,
    processingRef,
    playerId,
    sessionId,
    userId,
    playResult,
    setCombatOver,
    setIsProcessing,
    setReactionPrompt,
    setTurnState,
    showDice,
  ])

  return { triggerAiTurn }
}
