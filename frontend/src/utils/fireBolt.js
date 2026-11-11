export function isFireBolt(spell) {
  return ['fire bolt', '火焰射线'].includes(String(spell?.name_en || spell?.name || '').trim().toLowerCase())
}

export function fireBoltObject(combat, id) {
  return (combat?.objects || []).find(object => object.id === id) || null
}

export function fireBoltObjectError({ combat, id, playerId, checkRange = true }) {
  const object = fireBoltObject(combat, id)
  if (!object) return '物体已不在当前目标列表，请重新选择'
  if (!(object.hp_current > 0)) return '该物体已损毁，请重新选择'
  const point = object.position
  const origin = combat?.entity_positions?.[playerId]
  const valid = value => Number.isInteger(value?.x) && Number.isInteger(value?.y)
  if (!valid(point) || !valid(origin)) return '缺少物体或施法者的位置，请刷新战场'
  if (checkRange && Math.max(Math.abs(point.x - origin.x) * 5, Math.abs(point.y - origin.y) * 5,
    Math.abs((point.z || 0) - (origin.z || 0))) > 120) {
    return '火焰射线的目标必须在 120 尺内（24 格）'
  }
  return ''
}
