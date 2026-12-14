import { formatAdventureDiceLog } from './adventureDiceLog'
import { presentAdventureLog } from './adventureLogPresentation'

function hasDiceResult(log) {
  return log?.dice_result !== null && log?.dice_result !== undefined
}

function diceRows(diceResult) {
  if (Array.isArray(diceResult)) {
    return diceResult.filter(row => row && typeof row === 'object' && !Array.isArray(row))
  }
  if (diceResult && typeof diceResult === 'object') return [diceResult]
  return []
}

function diceRowToHistoryEntry(dice, fallbackContent = '') {
  if (!dice || typeof dice !== 'object' || Array.isArray(dice)) {
    return {
      kind: 'roll',
      label: '检定',
      dc: null,
      against: null,
      roll: null,
      mod: null,
      total: null,
      result: 'neutral',
      rawText: fallbackContent || '骰子结果',
    }
  }

  const reactionText = (dice.kind === 'reaction' || dice.reaction_type)
    ? formatAdventureDiceLog(dice)
    : null
  const outcome = String(dice.outcome || '')
  const roll = dice.d20 ?? dice.raw ?? dice.roll ?? null
  const modifier = dice.modifier === null || dice.modifier === undefined ? null : Number(dice.modifier)

  return {
    kind: 'roll',
    label: dice.label || dice.skill || dice.check_type || dice.spell_name || (reactionText ? 'Reaction' : '检定'),
    dc: dice.dc ?? null,
    against: dice.against ?? (dice.target_ac != null ? `AC ${dice.target_ac}` : null),
    roll,
    mod: Number.isFinite(modifier) ? modifier : null,
    total: dice.total ?? (dice.d20 != null && dice.modifier != null ? dice.d20 + dice.modifier : null),
    result: (dice.success === true || dice.hit === true || outcome === '成功' || /成功|通过/.test(outcome)) ? 'success' :
            (dice.success === false || dice.hit === false || outcome === '失败' || /失败|未通过/.test(outcome)) ? 'failure' :
            'neutral',
    rawText: reactionText || (!roll && fallbackContent ? fallbackContent : null),
  }
}

function appendDiceEntries(entries, diceResult, fallbackContent = '') {
  const rows = diceRows(diceResult)
  if (!rows.length) {
    if (fallbackContent) entries.push(diceRowToHistoryEntry(null, fallbackContent))
    return
  }
  rows.forEach(row => entries.push(diceRowToHistoryEntry(row)))
}

export function logsToHistoryEntries(logs = [], player) {
  const entries = []
  for (const l of logs) {
    if (!l) continue
    const role = l.role || ''
    const logType = l.log_type || ''
    const content = presentAdventureLog(l.content, role).trim()
    const dicePayload = role !== 'whisper' && hasDiceResult(l)
    if (!content && !dicePayload) continue

    if (role === 'dice' || logType === 'dice') {
      appendDiceEntries(entries, l.dice_result, content)
      continue
    }

    if (content) {
      if (role === 'dm') {
        const clean = stripJsonWrapper(content)
        entries.push({ kind: 'narration', txt: clean })
      } else if (role === 'player') {
        entries.push({
          kind: 'player',
          speaker: player?.name || '我',
          letter: (player?.name || '我').slice(0, 1),
          txt: content,
        })
      } else if (role === 'companion' || role.startsWith('companion_')) {
        const maybeName = role.startsWith('companion_')
          ? role.slice('companion_'.length)
          : l.speaker || l.companion_speaker || '队友'
        entries.push({
          kind: 'companion',
          speaker: maybeName,
          letter: maybeName.slice(0, 1),
          txt: content,
        })
      } else if (role === 'system' || logType === 'system') {
        entries.push({ kind: 'system', txt: content })
      } else {
        entries.push({ kind: 'narration', txt: content })
      }
    }

    if (dicePayload) appendDiceEntries(entries, l.dice_result)
  }
  return entries
}

function stripJsonWrapper(text) {
  const t = text.trim()
  if (t.startsWith('```') || t.startsWith('{')) {
    try {
      const s = t.replace(/^```(?:json)?\s*\n?/m, '').replace(/\n?\s*```\s*$/m, '').trim()
      const obj = JSON.parse(s)
      return obj.narrative || obj.content || t
    } catch {
      const m = t.match(/"narrative"\s*:\s*"((?:[^"\\]|\\.)*)"/s)
      if (m) return m[1].replace(/\\n/g, '\n').replace(/\\"/g, '"')
    }
  }
  return text
}
