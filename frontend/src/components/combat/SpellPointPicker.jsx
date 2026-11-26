import { useState } from 'react'
import { getGridTerrainKind } from '../../utils/combat'
import './SpellPointPicker.css'

export default function SpellPointPicker({ combat, playerId, teleport = false, arcaneCharge = false, sleep = false, directional = false, allowBlockedDirection = false, allowBlockedCenter = false, fireball = false, value, onChange }) {
  const origin = combat?.entity_positions?.[playerId]
  const [offset, setOffset] = useState({ x: 0, y: 0 })
  if (!origin) return <p role="status">战场位置尚未同步，请刷新后选择落点。</p>
  const left = Math.max(0, Math.min(13, origin.x - 3 + offset.x))
  const top = Math.max(0, Math.min(5, origin.y - 3 + offset.y))
  const occupants = Object.fromEntries(Object.entries(combat?.entity_positions || {}).map(([id, p]) => [`${p.x}_${p.y}`, id]))
  const atDrop = arcaneCharge && getGridTerrainKind(combat?.grid_data?.[value]) === 'drop'
  const cells = Array.from({ length: 49 }, (_, i) => ({ x: left + i % 7, y: top + Math.floor(i / 7) }))
  return <section className="spell-point-picker" aria-label={teleport ? '选择瞬移落点' : directional ? '选择法术方向' : '选择法术中心'}>
    <div className="spell-point-nav">
      <strong>{teleport ? '瞬移落点 · 30 尺' : sleep ? '睡眠中心 · 半径 20 尺' : directional ? '选择相对施法者的方向点' : '范围中心或方向点'}</strong>
      <button type="button" aria-label="地图向左" onClick={() => setOffset(o => ({ ...o, x: left - origin.x }))} disabled={left === 0}>←</button>
      <button type="button" aria-label="地图向上" onClick={() => setOffset(o => ({ ...o, y: top - origin.y }))} disabled={top === 0}>↑</button>
      <button type="button" aria-label="地图向下" onClick={() => setOffset(o => ({ ...o, y: top + 6 - origin.y }))} disabled={top === 5}>↓</button>
      <button type="button" aria-label="地图向右" onClick={() => setOffset(o => ({ ...o, x: left + 6 - origin.x }))} disabled={left === 13}>→</button>
    </div>
    <div className="spell-point-grid">
      {cells.map(point => {
        const key = `${point.x}_${point.y}`
        const id = occupants[key]
        const entity = combat?.entities?.[id]
        const terrain = getGridTerrainKind(combat?.grid_data?.[key])
        const distance = Math.max(Math.abs(origin.x - point.x), Math.abs(origin.y - point.y))
        const wall = ['wall', 'blocking', 'blocker', 'opaque', 'total_cover'].includes(terrain)
        const disabled = (wall && !allowBlockedDirection && !allowBlockedCenter && !fireball) || (teleport && (distance > 6 || Boolean(id))) || (sleep && distance > 18)
        const drop = arcaneCharge && terrain === 'drop'
        const name = id === playerId ? '自己' : entity?.name || (id ? '单位' : wall ? '阻挡' : drop ? '落差' : terrain === 'hazard' ? '危险' : '空格')
        return <button key={key} type="button" disabled={disabled} aria-pressed={value === key}
          aria-label={`${name} ${point.x},${point.y} · ${distance * 5} 尺`}
          title={`${name} (${point.x}, ${point.y})`} data-kind={id ? (entity?.is_enemy ? 'enemy' : 'ally') : drop ? 'charge-drop' : terrain}
          onClick={() => onChange(key)}>{id ? name.slice(0, 2) : wall ? '▧' : drop ? '↓' : terrain === 'hazard' ? '!' : '·'}</button>
      })}
    </div>
    <p role="status">{value ? `已选择 (${value.replace('_', ', ')})` : '点选一格。箭头可查看其他位置。'}{fireball ? ' 可选择墙格；火球遇实墙会在近侧爆开，请核对预计爆点。' : atDrop ? ' 落点有落差，可能触发坠落。服务器会确认高度与视线。' : teleport ? ' 视线与空位由服务器确认。' : sleep ? ' 范围包含敌我，按当前生命值结算。' : allowBlockedDirection ? ' 方向点只确定朝向；直线会被实墙阻断，范围内敌我均可能受影响。' : ' 请核对下方影响范围；最终射程、视线与效果由服务器确认。'}</p>
  </section>
}
