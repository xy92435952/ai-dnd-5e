import { useMemo } from 'react'
import { getLocationGraphMap, travelAction } from '../../utils/locationGraph'
import '../../styles/p2-exploration-map.css'

const pinKinds = [['npcs', '人物'], ['objects', '物件'], ['clues', '线索']]

export function MapPins({ pins, expanded = false }) {
  const groups = pinKinds.filter(([kind]) => pins?.[kind]?.length)
  if (!groups.length) return null
  if (!expanded) return <span className="map-pin-counts">
    {groups.map(([kind, label]) => <span key={kind} title={pins[kind].map(pin => pin.name || pin.title).join('、')}>
      {label} {pins[kind].length}
    </span>)}
  </span>
  return <dl className="map-pin-ledger">{groups.map(([kind, label]) => (
    <div key={kind}><dt>{label}</dt><dd>{pins[kind].map(pin => (
      <span key={pin.id}>{pin.name || pin.title}</span>
    ))}</dd></div>
  ))}</dl>
}

export function TravelButton({ route, onTravel, blockedReason }) {
  if (!route || !onTravel) return null
  const action = travelAction(route)
  const gated = route.locked || route.tone === 'gated'
  return <button type="button" className="map-travel" data-gated={gated}
    disabled={Boolean(blockedReason)} title={blockedReason || route.guidance}
    aria-label={action} onClick={() => onTravel(action)}>
    <span aria-hidden="true">{gated ? '◇' : '➤'}</span> {action}
  </button>
}

export default function ParchmentMiniMap({ graph, onOpen, onTravel, blockedReason }) {
  const map = useMemo(() => getLocationGraphMap(graph), [graph])
  const node = map?.currentNode
  if (!node) return null
  const routes = node.routes.slice(0, 3)
  return <section className="parchment-mini-map" aria-label="探索小地图">
    <header>
      <strong title={node.name}>✥ {node.name}</strong>
      <small>已踏足 {map.visitedCount}/{map.totalCount}</small>
      <MapPins pins={node.pins} />
      <button type="button" onClick={onOpen}>展开羊皮全图</button>
    </header>
    {routes.length > 0 && <div className="mini-map-routes">
      {routes.map(route => <TravelButton key={route.id} route={route} onTravel={onTravel} blockedReason={blockedReason} />)}
    </div>}
    {routes.length > 0 && blockedReason && <small className="map-blocked">{blockedReason}</small>}
  </section>
}
