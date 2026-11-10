import { getSpellCastDisabledReason } from './combat'

export function spellMissileCount(spell, level) {
  return spell?.name_en === 'Magic Missile' ? Math.max(3, Math.min(11, Number(level) + 2)) : 0
}

export function spellMissileTargets(spell, level, choices, selectedTarget) {
  return Array.from({ length: spellMissileCount(spell, level) }, (_, i) => choices?.[i] ?? selectedTarget ?? '')
}

export function spellMissileDisabledReason(options, targets) {
  for (const [index, target] of targets.entries()) {
    if (!target || !options.combat?.entities?.[target]) return `请为第 ${index + 1} 枚飞弹选择目标`
    const reason = getSpellCastDisabledReason({ ...options, selectedTarget: target })
    if (reason) return `第 ${index + 1} 枚：${reason}`
    const positions = options.combat?.entity_positions || {}
    const from = positions[options.playerId], to = positions[target]
    if (from && to && Math.max(Math.abs(from.x - to.x), Math.abs(from.y - to.y)) > 24) return `第 ${index + 1} 枚：目标超出 120 尺射程`
  }
  return ''
}
