import { buildMovementPathCells, difficultTerrainDetail } from './movementCost'

export function buildLongJumpPreview({ profile, mode, from, to, terrainDetails = {}, gridData = {},
  turnState = {}, reservedMovementCost = 0, dragging = false } = {}) {
  const path = buildMovementPathCells(from, to)
  const approach = mode === 'running' ? 2 : 0
  const approachPath = path.slice(0, approach)
  const landing = path.at(-1)
  const groundContacts = path.length > approach ? [...approachPath, landing] : approachPath
  const distance = (path.length - approach) * 5
  const maximum = profile?.[`${mode}_long_jump_feet`]
  const terrain = cell => gridData[cell.cell]?.hazard ? 'hazard' : String(terrainDetails[cell.cell]?.terrain || gridData[cell.cell]?.terrain
    || gridData[cell.cell]?.type || gridData[cell.cell] || '').toLowerCase().replaceAll('-', '_')
  const difficult = cell => Boolean(difficultTerrainDetail(cell.cell,
    { terrainDetails, gridData, z: to?.z ?? from?.z ?? 0 }))
  const extra = turnState.mobile_ignores_difficult_terrain ? 0 : approachPath.filter(difficult).length
  const totalCost = path.length + extra + reservedMovementCost
  const remaining = (turnState.movement_max ?? 6) - (turnState.movement_used ?? 0)
  let blockedReason = ''
  if (!profile || !from) blockedReason = '请先同步角色的跳远数据。'
  else if (dragging) blockedReason = '当前跳远入口暂不支持拖拽或救援同行。'
  else if (distance <= 0) blockedReason = approach ? '助跑跳远需要先前进10尺再起跳。' : '请选择不同的落点。'
  else if (distance > maximum) blockedReason = `本次跳远${distance}尺，超过${maximum}尺上限。`
  else if (totalCost > remaining) blockedReason = `跳远与助跑需要${totalCost}格移动力，剩余${remaining}格。`
  const landingCheck = landing && difficult(landing)
  const touchesDrop = groundContacts.some(cell => terrain(cell) === 'drop')
  return { path, groundContacts, totalCost, blockedReason, jumpDistance: distance,
    notice: `${approach ? '先助跑10尺，再' : '立定'}跳远${distance}尺${landingCheck ? '；困难地形落地需DC10杂技，失败倒地' : ''}${approachPath.some(cell => terrain(cell) === 'hazard') ? '；助跑途经危险地形，将逐格承受影响' : ''}${touchesDrop ? '，接触落差时按实际高度判定坠落' : ''}` }
}
