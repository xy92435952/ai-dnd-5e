export function isBlight(spell) {
  return ['blight', '枯萎', '枯萎术'].includes(String(spell?.name_en || spell?.name || '').trim().toLowerCase())
}

export function blightPlant(combat, id) {
  return (combat?.plants || []).find(plant => plant.id === id) || null
}

export function blightPlantError({ combat, id, playerId, checkRange = true }) {
  const plant = blightPlant(combat, id)
  if (!plant) return '植物已不在当前目标列表，请重新选择'
  if (plant.withered || plant.hp_current === 0) return '该植物已枯死或损毁，请重新选择'
  const point = plant.position, origin = combat?.entity_positions?.[playerId]
  const valid = value => Number.isInteger(value?.x) && Number.isInteger(value?.y)
    && (value.z === undefined || Number.isFinite(value.z) && value.z >= 0)
  if (!valid(point) || !valid(origin)) return '缺少植物或施法者的位置，请刷新战场'
  if (checkRange && Math.max(Math.abs(point.x - origin.x) * 5, Math.abs(point.y - origin.y) * 5,
    Math.abs((point.z || 0) - (origin.z || 0))) > 30) return '枯萎术的目标必须在 30 尺内（6 格）'
  return ''
}
