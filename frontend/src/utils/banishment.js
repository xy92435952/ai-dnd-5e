export function isBanishment(spell) {
  return ['banishment', '驱逐术', '放逐术'].includes(String(spell?.name_en || spell?.name || '').toLowerCase())
}

export function banishmentStatus(entity) {
  return entity?.banishment || entity?.class_resources?.banishment || entity?.class_resources?.world_presence || null
}

export function isBanished(entity) {
  return ['active', 'return_pending', 'departed'].includes(banishmentStatus(entity)?.status)
}

export function banishmentLabel(entity) {
  const status = banishmentStatus(entity)
  if (status?.status === 'departed') return '已放逐离场'
  if (status?.status === 'return_pending') return '等待返场空格'
  if (status?.status === 'active') return Number.isFinite(status.rounds_remaining)
    ? `暂时放逐 · 剩余 ${status.rounds_remaining} 轮` : '暂时放逐'
  return ''
}

export function banishmentActionReason(entity) {
  return isBanished(entity) ? `${banishmentLabel(entity)}；请切换至在场队员继续冒险。角色卡和存档仍然保留。` : ''
}

export function banishmentTargetError({ ids, level, playerId, combat }) {
  const maximum = Math.max(1, level - 3)
  if (!ids?.length || ids.length > maximum || new Set(ids).size !== ids.length) return `请选择 1–${maximum} 个不同目标`
  const origin = combat?.entity_positions?.[playerId]
  for (const id of ids) {
    const entity = combat?.entities?.[id]
    const point = combat?.entity_positions?.[id]
    if (!entity || !origin || !point || isBanished(entity) || entity.conditions?.includes('dead')) return '目标已离场，请重新选择'
    if (Math.max(Math.abs(point.x - origin.x), Math.abs(point.y - origin.y)) > 12) return '每个放逐目标都必须在 60 尺内'
  }
  return ''
}
