import { getSpellCastDisabledReason } from './combat'

export function spellRayCount(spell, level) {
  return spell?.name_en === 'Scorching Ray' ? Math.max(3, Math.min(10, Number(level) + 1)) : 0
}

export function spellRayTargets(spell, level, choices, selectedTarget) {
  return Array.from({ length: spellRayCount(spell, level) }, (_, i) => choices?.[i] ?? selectedTarget ?? '')
}

export function spellRayDisabledReason(options, targets) {
  for (const [index, target] of targets.entries()) {
    if (!target || !options.combat?.entities?.[target]) return `请为第 ${index + 1} 束射线选择目标`
    const reason = getSpellCastDisabledReason({ ...options, selectedTarget: target })
    if (reason) return `第 ${index + 1} 束：${reason}`
    const positions = options.combat?.entity_positions || {}
    const from = positions[options.playerId], to = positions[target]
    if (from && to && Math.max(Math.abs(from.x - to.x), Math.abs(from.y - to.y)) > 24) return `第 ${index + 1} 束：目标超出 120 尺射程`
  }
  return ''
}
