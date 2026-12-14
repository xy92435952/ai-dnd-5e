/** Server-authoritative exploration checks, including recoverable continuation. */
import { useState, useCallback } from 'react'
import { useGameStore } from '../store/gameStore'
import { gameApi } from '../api/client'
import { JuiceAudio } from '../juice'
import { getLuckyPointsRemaining } from '../utils/lucky'
import { getBardicInspiration } from '../utils/bardicInspiration'

function continuation(result, check) {
  return {
    actionText: `[${check.check_type}检定 ${result.success ? '成功' : '失败'}: ${result.total} vs DC${result.dc ?? check.dc}] 我的行动："${result.context || check.context || ''}"`,
    resolutionId: result.check_id || check.check_id,
  }
}

export function useSkillCheck({ sessionId, playerId, player = null, characters = [], addLog, onTableRoll, onLuckySpent = null, onBardicInspirationSpent = null }) {
  const showDice = useGameStore(s => s.showDice)
  const [pendingCheck, setPendingCheck] = useState(null)
  const [checkRolling, setCheckRolling] = useState(false)

  const rollPending = useCallback(async () => {
    if (!pendingCheck || checkRolling) return null
    if (pendingCheck.phase === 'resolved' && pendingCheck.result) {
      return continuation(pendingCheck.result, pendingCheck)
    }
    setCheckRolling(true)
    try {
      const checkCharacter = characters.find(character => character.id === pendingCheck.character_id) || player
      const useLucky = Boolean(pendingCheck.use_lucky) && getLuckyPointsRemaining(checkCharacter) > 0
      const useBardic = Boolean(pendingCheck.use_bardic_inspiration) && Boolean(getBardicInspiration(checkCharacter))
      const result = await gameApi.skillCheck({
        session_id: sessionId,
        character_id: pendingCheck.character_id || playerId,
        ...(pendingCheck.check_id ? { check_id: pendingCheck.check_id } : { skill: pendingCheck.check_type, dc: pendingCheck.dc }),
        ...(useLucky ? { use_lucky: true } : {}),
        ...(useBardic ? { use_bardic_inspiration: true } : {}),
      })
      // Keep the committed result available if narration fails or the page reloads.
      setPendingCheck({ ...pendingCheck, check_id: result.check_id, phase: 'resolved', result })
      if (result.lucky?.spent) onLuckySpent?.(result.lucky.lucky_points_remaining)
      if (result.bardic_inspiration?.spent) onBardicInspirationSpent?.(result.bardic_inspiration.uses_remaining)
      if (onTableRoll && result.check_id) {
        onTableRoll({
          ...pendingCheck, ...result, type: 'dice_roll_ceremony', phase: 'resolved', result,
          actor_name: result.actor_name || checkCharacter?.name || '冒险者',
          actor_character_id: pendingCheck.character_id || playerId,
        })
      } else showDice({
        faces: 20, result: result.d20, label: `${pendingCheck.check_type}检定`,
        count: result.other_roll == null ? 1 : 2,
        checkType: 'ability', criticalOutcomes: Boolean(result.house_rule),
        source: 'server', otherRoll: result.other_roll,
      })
      const rolls = result.other_roll == null ? `d20=${result.d20}` : `d20=${result.d20}/${result.other_roll}`
      const lucky = result.lucky?.spent ? ` [Lucky ${result.lucky.d20_before}->${result.lucky.d20_after}]` : ''
      const bardic = result.bardic_inspiration?.spent ? ` [Bardic ${result.bardic_inspiration.die}+${result.bardic_inspiration.roll}]` : ''
      addLog('dice', `${pendingCheck.check_type}检定 (DC ${result.dc ?? pendingCheck.dc})：${rolls} +${result.modifier}${result.proficient ? ' [熟练]' : ''}${result.advantage ? ' [优势]' : ''}${result.disadvantage ? ' [劣势]' : ''}${lucky}${bardic} = ${result.total} → ${result.success ? '✅ 成功' : '❌ 失败'}`, 'dice', { dice_result: result })
      try {
        if (result.success) JuiceAudio.unlock()
        else JuiceAudio.miss()
      } catch { /* Audio never changes resolution. */ }
      return continuation(result, pendingCheck)
    } catch (error) {
      addLog('system', `检定未完成: ${error.message}`, 'system')
      // A network error may occur after commit: retry the same check ID.
      return null
    } finally {
      setCheckRolling(false)
    }
  }, [pendingCheck, checkRolling, sessionId, playerId, player, characters, addLog, onLuckySpent, onBardicInspirationSpent, showDice, onTableRoll])

  return { pendingCheck, setPendingCheck, checkRolling, rollPending }
}
