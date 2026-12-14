import { useMemo, useState } from 'react'
import Overlay from './Overlay'
import { checkLabel, getLocationGraphMap, mapLabel } from '../../utils/locationGraph'
import { MapPins, TravelButton } from './ParchmentMiniMap'
import { formatTacticalRole } from '../../utils/combatTacticalContext'

function findNode(nodes, id) {
  return nodes.find(node => String(node.id) === String(id))
}

function edgeClass(edge) {
  return [
    'location-map-edge',
    edge.locked || edge.dc != null || edge.checkType ? 'locked' : '',
    edge.hidden ? 'hidden' : '',
  ].filter(Boolean).join(' ')
}

function valueList(values) {
  return Array.isArray(values) ? values.filter(Boolean) : []
}

function DetailPills({ values, empty = '暂无情报' }) {
  const items = valueList(values)
  if (!items.length) return <p className="location-map-muted">{empty}</p>
  return (
    <div className="location-map-pill-list">
      {items.map(value => <span key={value}>{value}</span>)}
    </div>
  )
}

function routeBadges(route) {
  const badges = []
  const push = (label, tone = '') => badges.push({ label, tone })
  if (route.locked) push('上锁', 'warn')
  if (route.oneWay) push('单向')
  if (route.requiresKey) push(`钥匙 · ${route.requiresKey}`, 'warn')
  if (route.dc != null || route.checkType) push(checkLabel(route), 'warn')
  if (route.destinationActiveEncounter) push('已选遭遇', 'danger')
  else if (route.destinationEncounterCount > 0) push(`遭遇 ${route.destinationEncounterCount}`, 'danger')
  if (!badges.length && route.label) push(route.label)
  return badges
}

function RouteSummary({ routes }) {
  if (!routes?.length) return null
  const gated = routes.filter(route => route.locked || route.tone === 'gated').length
  const oneWay = routes.filter(route => route.oneWay).length
  const unvisited = routes.filter(route => !route.destinationVisited).length
  const encounters = routes.filter(route => route.destinationEncounterCount > 0).length
  return (
    <div className="location-map-route-summary" aria-label="出口概览">
      <span><b>{routes.length}</b> 出口</span>
      {gated > 0 && <span className="warn"><b>{gated}</b> 受阻</span>}
      {oneWay > 0 && <span><b>{oneWay}</b> 单向</span>}
      {unvisited > 0 && <span><b>{unvisited}</b> 前沿</span>}
      {encounters > 0 && <span className="danger"><b>{encounters}</b> 沿途遭遇</span>}
    </div>
  )
}

function SelectedLocationStatus({ node }) {
  if (!node) return null
  const routes = Array.isArray(node.routes) ? node.routes : []
  const encounterCount = Number(node.encounterCount || 0)
  const planTone = node.travelPlan?.tone || (node.current ? 'current' : 'muted')
  const planLabel = node.travelPlan?.label || (node.current ? '当前所在' : '路线未知')
  const items = [
    { label: '焦点', value: node.current ? '所在' : '已选地点', tone: node.current ? 'current' : '' },
    { label: '路线', value: planLabel, tone: planTone },
    { label: '通路与出口', value: `${routes.length} 条出口` },
    {
      label: '遭遇情报',
      value: encounterCount > 0 ? `${encounterCount} 场已知遭遇` : '暂无已知遭遇',
      tone: encounterCount > 0 ? 'danger' : 'muted',
    },
  ]

  return (
    <div
      className="location-map-selected-status"
      role="status"
      aria-live="polite"
      aria-label={`地点概况 · ${node.name || '地点'}`}
    >
      {items.map(item => (
        <span key={item.label} className={item.tone || ''}>
          <b>{item.label}</b>
          {item.value}
        </span>
      ))}
    </div>
  )
}

function RouteList({ routes, locationName = '已选地点', onTravel, blockedReason }) {
  if (!routes?.length) return <p className="location-map-muted">尚未探明通往别处的出口。</p>
  return (
    <>
      <RouteSummary routes={routes} />
      <ul className="location-map-route-list" aria-label={`通路起点 · ${locationName}`}>
        {routes.map(route => (
          <li key={`${route.id}-${route.destinationId}`} className={route.locked ? 'locked' : (route.tone || '')}>
            <div className="location-map-route-main">
              <span>{route.destinationName}</span>
              {route.guidance && <em>{route.guidance}</em>}
              {route.destinationEncounterNames.length > 0 && <em>{route.destinationEncounterNames.join(' / ')}</em>}
              {route.actionHint && <small>{route.actionHint}</small>}
              <TravelButton route={route} onTravel={onTravel} blockedReason={blockedReason} />
            </div>
            <div className="location-map-route-meta">
              {routeBadges(route).map(badge => <b key={badge.label} className={badge.tone || ''}>{badge.label}</b>)}
            </div>
          </li>
        ))}
      </ul>
    </>
  )
}

function TravelPlanSummary({ plan, onTravel, blockedReason }) {
  if (!plan) return null
  const path = Array.isArray(plan.path) ? plan.path.filter(Boolean) : []
  return (
    <div className={`location-map-travel-plan ${plan.tone || ''}`} aria-label="从当前位置出发">
      <div className="location-map-travel-head">
        <span>{plan.label}</span>
        {plan.steps != null && <b>{plan.steps} 步</b>}
      </div>
      <p>{plan.detail}</p>
      {path.length > 1 && <em>{path.join(' → ')}</em>}
      {plan.nextAction && <small>{plan.nextAction}</small>}
      <TravelButton route={plan.nextRoute} onTravel={onTravel} blockedReason={blockedReason} />
      {plan.encounterCue && <small className="encounter-cue">{plan.encounterCue}</small>}
    </div>
  )
}

function encounterHandoff(encounter, nodeCurrent, disabled, disabledReason) {
  if (disabled) return disabledReason || '遭遇选择已暂停。'
  if (encounter.selected) {
    return nodeCurrent ? '已选为此地的下场遭遇。' : '已选为另一处的下场遭遇。'
  }
  if (encounter.status !== 'available') return '当前无法选择此遭遇。'
  return nodeCurrent ? '可选作下场战斗的遭遇。' : '抵达此地后才能选择。'
}

function EncounterCard({
  encounter,
  selecting,
  nodeCurrent = false,
  disabled = false,
  disabledReason = '',
  onSelectEncounter,
}) {
  const canSelect = encounter.status === 'available' && !encounter.selected && onSelectEncounter && !disabled && nodeCurrent
  const locationSelectReason = '请先前往该地点，再选择此遭遇。'
  const selectTitle = disabled ? disabledReason : !nodeCurrent ? locationSelectReason : undefined
  const handoff = encounterHandoff(encounter, nodeCurrent, disabled, disabledReason)
  return (
    <article className="location-encounter-card">
      <div className="location-encounter-card-head">
        <strong>{encounter.name}</strong>
        <span>{encounter.selected ? '已选定' : mapLabel(encounter.status)}</span>
      </div>
      <div className="location-encounter-meta">
        {encounter.difficulty && <span>{mapLabel(encounter.difficulty)}</span>}
        {encounter.xpBudget != null && <span>{encounter.xpBudget} 经验</span>}
        {encounter.environmentPressureTags.map(tag => <span key={tag}>{tag}</span>)}
      </div>
      {encounter.intel?.length > 0 && (
        <div className="location-encounter-intel" aria-label="遭遇情报">
          {encounter.intel.map(item => (
            <span key={item.key} className={item.tone || ''}>
              <b>{item.label}</b>
              <em>{item.detail}</em>
            </span>
          ))}
        </div>
      )}
      <DetailPills values={encounter.enemyNames} empty="敌情尚未探明。" />
      {encounter.enemyRoles.length > 0 && (
        <p className="location-map-muted">
          {encounter.enemyRoles.map(role => `${role.name}${role.role ? ` · ${formatTacticalRole(role.role)}` : ''}`).join(' / ')}
        </p>
      )}
      <div className="location-encounter-columns">
        <div>
          <h5>地形与掩体</h5>
          <DetailPills values={[...encounter.terrain, ...encounter.cover]} />
        </div>
        <div>
          <h5>遭遇目标</h5>
          <DetailPills values={encounter.objectives} />
        </div>
        <div>
          <h5>环境险情</h5>
          <DetailPills values={encounter.hazards} />
        </div>
        <div>
          <h5>战利品线索</h5>
          <DetailPills values={encounter.rewardHints} />
        </div>
      </div>
      <p className="location-map-muted location-encounter-handoff">{handoff}</p>
      {encounter.tactics && <p className="location-map-muted">{encounter.tactics}</p>}
      {onSelectEncounter && (
        <div className="location-encounter-action" role="group" aria-label={`遭遇操作 · ${encounter.name}`}>
          <button
            type="button"
            className="btn-fantasy location-encounter-select"
            disabled={!canSelect || selecting}
            title={selectTitle}
            onClick={() => onSelectEncounter(encounter.id)}
          >
            {selecting ? '选择中…' : encounter.selected ? '已选定' : !nodeCurrent ? '先前往此地' : '选为下场遭遇'}
          </button>
        </div>
      )}
    </article>
  )
}

function NodeMarker({ node, selected, onSelect }) {
  const className = [
    'location-map-node',
    node.current ? 'current' : '',
    selected ? 'selected' : '',
    node.visited ? 'visited' : 'unknown',
    node.encounterCount > 0 ? 'has-encounter' : '',
  ].filter(Boolean).join(' ')

  return (
    <button
      type="button"
      className={className}
      style={{
        '--location-map-node-x': `${node.x}%`,
        '--location-map-node-y': `${node.y}%`,
      }}
      title={[node.name, node.description, node.encounterNames.join(' / ')].filter(Boolean).join('\n')}
      aria-label={`${node.name}${node.current ? ' 当前所在' : ''}${node.visited ? ' 已踏足' : ' 迷雾前沿'}`}
      aria-pressed={selected}
      onClick={() => onSelect(node.id)}
    >
      <span className="location-map-node-dot" aria-hidden="true">{node.current ? "✥" : "◆"}</span>
      <span className="location-map-node-name">{node.name}</span>
      <MapPins pins={node.pins} />
      {node.encounterCount > 0 && <span className="location-map-node-badge">{node.encounterCount}</span>}
    </button>
  )
}

export default function LocationMapModal({
  graph,
  selectingTemplateId = '',
  disabled = false,
  disabledReason = '',
  onSelectEncounter,
  onClose,
  onTravel,
  travelBlockedReason = '',
}) {
  const map = useMemo(() => getLocationGraphMap(graph), [graph])
  const blockReason = disabledReason || '房间正在重新同步，请恢复连接后再选择遭遇。'
  const blockedReason = travelBlockedReason || (disabled ? blockReason : '')
  const travel = onTravel && (text => {
    if (blockedReason) return
    onTravel(text)
    onClose()
  })
  const [selectedId, setSelectedId] = useState(map?.currentId || '')
  const selectedNode = useMemo(() => (
    map?.nodes.find(node => String(node.id) === String(selectedId)) || map?.currentNode || null
  ), [map, selectedId])

  return (
    <Overlay onClose={onClose}>
      <div className="location-map-head">
        <div>
          <h3>羊皮卷地城图</h3>
          <p>{map?.currentNode?.name || '尚未确定位置'}</p>
        </div>
        <button onClick={onClose} aria-label="合起地图">×</button>
      </div>

      {!map ? (
        <p className="checkpoint-empty">尚未绘制地城图。</p>
      ) : (
        <>
          <div className="location-map-summary" aria-label="地图概览">
            <span><b>{map.visitedCount}</b> 已踏足</span>
            <span><b>{map.totalCount}</b> 已知地点</span>
            {map.encounterCount > 0 && <span><b>{map.encounterCount}</b> 遭遇</span>}
            {map.activeEncounter && (
              <span className="active-encounter" title={map.activeEncounter.locationName}>
                <b>已选定</b> {map.activeEncounter.name}
              </span>
            )}
          </div>

          <div className="map-folio">
            <div className="map-sheet">
              <div className="location-map-canvas" aria-label="地城图"
                style={{ '--map-rows': Math.ceil(map.nodes.length / Math.min(4, Math.ceil(Math.sqrt(map.nodes.length)))) }}>
                <svg className="map-compass" viewBox="-50 -50 100 100" aria-hidden="true">
                  <circle r="34" /><circle r="31" /><circle r="12" />
                  {Array.from({ length: 8 }, (_, i) => (
                    <g key={i} transform={`rotate(${45 * i}) scale(${i % 2 ? 0.68 : 1})`}>
                      <path d="M-5 -9 L0 -43 L5 -9 L0 0Z" /><path d="M0 0 V-43 L5 -9Z" fill="currentColor" />
                    </g>
                  ))}
                  <text x="0" y="-44">北</text>
                </svg>
                <svg className="location-map-svg" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
                  {map.edges.map(edge => {
                    const from = findNode(map.nodes, edge.from)
                    const to = findNode(map.nodes, edge.to)
                    if (!from || !to) return null
                    return (
                      <line
                        key={edge.id}
                        className={edgeClass(edge)}
                        x1={from.x}
                        y1={from.y}
                        x2={to.x}
                        y2={to.y}
                      />
                    )
                  })}
                </svg>
                {map.edges.filter(edge => edge.locked || edge.dc != null || edge.checkType).map(edge => {
                  const a = findNode(map.nodes, edge.from)
                  const b = findNode(map.nodes, edge.to)
                  return <span key={edge.id} aria-hidden="true" className="map-lock"
                    style={{ '--gate-x': `${(a.x + b.x) / 2}%`, '--gate-y': `${(a.y + b.y) / 2}%` }}>
                    <svg width="12" height="13" viewBox="0 0 14 16" fill="none" stroke="currentColor" strokeWidth="1.6">
                      <path d="M4 7V5a3 3 0 0 1 6 0v2" /><rect x="2" y="7" width="10" height="7" rx="1" /><path d="M7 9v3" />
                    </svg>{edge.dc != null && ` DC ${edge.dc}`}
                  </span>
                })}
                {map.nodes.map(node => (
                  <NodeMarker
                    key={node.id}
                    node={node}
                    selected={String(selectedNode?.id) === String(node.id)}
                    onSelect={setSelectedId}
                  />
                ))}
              </div>
            </div>
            <div className="location-map-detail-grid">
              <section>
                <h4>{selectedNode?.current ? '所在' : '已选地点'}</h4>
                <strong>{selectedNode?.name}</strong>
                {selectedNode?.description && <p>{selectedNode.description}</p>}
                <SelectedLocationStatus node={selectedNode} />
                <MapPins pins={selectedNode?.pins} expanded />
                {blockedReason && onTravel && <p className="map-blocked">{blockedReason}</p>}
                <TravelPlanSummary plan={selectedNode?.travelPlan} onTravel={travel} blockedReason={blockedReason} />
                {selectedNode?.encounterCount > 0 && (
                  <p className="location-map-muted">{selectedNode.encounterCount} 场已知遭遇。</p>
                )}
              </section>
              <section>
                <h4>通路与出口</h4>
                <RouteList routes={selectedNode?.routes || []} locationName={selectedNode?.name}
                  onTravel={selectedNode?.current ? travel : undefined} blockedReason={blockedReason} />
              </section>
            </div>
          </div>
          {selectedNode?.encounters?.length > 0 && (
            <div className="location-encounter-list" aria-label="此地已知遭遇" aria-live="polite">
              {disabled && onSelectEncounter && (
                <div role="status" className="multiplayer-sync-guard adventure-modal-sync-guard">
                  <strong>同步暂停</strong>
                  <span>{blockReason}</span>
                </div>
              )}
              {selectedNode.encounters.map(encounter => (
                <EncounterCard
                  key={encounter.id || encounter.name}
                  encounter={encounter}
                  selecting={String(selectingTemplateId) === String(encounter.id)}
                  nodeCurrent={Boolean(selectedNode?.current)}
                  disabled={disabled}
                  disabledReason={blockReason}
                  onSelectEncounter={onSelectEncounter}
                />
              ))}
            </div>
          )}

          {map.nodes.some(node => node.encounterCount > 0) && (
            <div className="location-map-encounters" role="group" aria-label="已知遭遇索引">
              {map.nodes.filter(node => node.encounterCount > 0).map(node => (
                <button
                  key={node.id}
                  type="button"
                  className={String(selectedNode?.id) === String(node.id) ? 'selected' : ''}
                  aria-label={`查看${node.name}的遭遇`}
                  aria-pressed={String(selectedNode?.id) === String(node.id)}
                  title={node.encounterNames.join(' / ') || `${node.encounterCount} 场遭遇`}
                  onClick={() => setSelectedId(node.id)}
                >
                  <b>{node.name}</b>
                  {node.encounterNames.length > 0 ? node.encounterNames.join(' / ') : `${node.encounterCount} 场遭遇`}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </Overlay>
  )
}
