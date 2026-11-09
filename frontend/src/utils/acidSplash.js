import { isBanished } from './banishment'
import { isCombatEntityDead } from './combat'

export function isAcidSplash(spell) {
  return ['acid splash', '酸液飞溅'].includes(String(spell?.name_en || spell?.name || '').toLowerCase())
}

export function acidSplashTargetError({ ids, playerId, combat }) {
  if (!ids?.length || ids.length > 2 || new Set(ids).size !== ids.length) return '请选择 1–2 个不同的生物目标'
  const positions = combat?.entity_positions || {}
  const validPoint = point => Number.isInteger(point?.x) && Number.isInteger(point?.y)
  const origin = positions[playerId]
  if (!validPoint(origin)) return '施法者位置不可用，请刷新战场'
  for (const id of ids) {
    const entity = combat?.entities?.[id]
    const point = positions[id]
    if (!entity || !validPoint(point) || isBanished(entity) || isCombatEntityDead(entity)) return '目标已离场或死亡，请重新选择'
    if (Math.max(Math.abs(point.x - origin.x), Math.abs(point.y - origin.y)) > 12) return '每个酸液目标都必须在 60 尺内'
  }
  if (ids.length === 2) {
    const [first, second] = ids.map(id => positions[id])
    if (Math.max(Math.abs(first.x - second.x), Math.abs(first.y - second.y)) > 1) return '酸液飞溅的两个目标必须彼此相距不超过 5 尺'
  }
  return ''
}
