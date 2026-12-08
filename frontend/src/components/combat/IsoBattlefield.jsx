import { createElement, Suspense, useEffect, useRef, useState } from 'react'
import IsoBattlefieldCell from './IsoBattlefieldCell'
import TerrainMark from './TerrainMark'
import IsoUnit from './IsoUnit'
import { buildCombatSceneViewModel } from '../../utils/combatSceneViewModel'

function IsoBattlefieldGrid({ scene, zoom, playerId, onActivate, onHover, onLeave }) {
  return (
    <div className="iso-battlefield" style={{ '--battlefield-zoom': zoom }}>
      <div className="iso-grid" style={{
        '--iso-grid-columns': `repeat(${scene.viewWidth}, var(--combat-cell-size, 54px))`,
        '--iso-grid-rows': `repeat(${scene.viewHeight}, var(--combat-cell-size, 54px))`,
      }}>
        {scene.cells.map(cell => {
          const { unit, prop } = cell
          const classes = [
            'iso-cell', cell.isWall ? 'wall' : unit?.isTarget ? 'target' : cell.isHazard ? 'hazard' : cell.isObjective ? 'objective' : '',
            cell.detail?.terrain === 'difficult' && 'difficult', cell.isRoute && 'movement-route',
            cell.isDestination && 'movement-destination', cell.isReachable && 'movement-reachable',
            cell.coverPathHint && 'cover-path', cell.isThreat && 'threat', cell.isAoeRing && 'aoe',
            cell.isAoeRing && cell.aoeTemplate && `aoe-${cell.aoeTemplate}`, cell.isAoeCenter && 'aoe-center',
          ].filter(Boolean).join(' ')
          return (
            <IsoBattlefieldCell key={cell.key} gridKey={cell.key} className={classes}
              interactive={cell.interactive} disabledReason={cell.disabledReason}
              title={cell.title} ariaLabel={cell.ariaLabel}
              onClick={() => onActivate(cell)} onMouseEnter={() => onHover(cell)} onMouseLeave={() => onLeave(cell)}>
              {prop && <span className="battlefield-prop-mark" data-prop-state={prop.state}
                data-selected={prop.isSelected} aria-hidden="true">{prop.symbol}<small>{prop.label}</small></span>}
              {unit
                ? <IsoUnit ent={unit.entity} entId={unit.id} tokenLabel={unit.tokenLabel} playerId={playerId}
                    isCurTurn={unit.isCurTurn} isTarget={unit.isTarget} isHelpTarget={unit.canHelp} feedback={unit.feedback} />
                : !prop && <TerrainMark terrain={cell.detail?.terrain || (cell.terrainKind !== 'floor' ? cell.terrainKind : '')} />}
            </IsoBattlefieldCell>
          )
        })}
      </div>
    </div>
  )
}

function MovementPreview({ scene, picked, onConfirm, onCancel }) {
  const { preview, previewState, remaining, risk, leavesReach } = scene
  return (
    <div className="movement-preview" role="status" aria-live="polite">
      <div><strong>{preview ? `路线预览 · ${previewState?.totalCost ?? '—'} 格移动力` : '选择目的地，查看路线后确认移动'}</strong>
        {preview && <p>{previewState?.disabledReason || `${previewState?.totalCost} 格 / 剩余 ${remaining} 格`}
          {previewState?.jumpNotice && ` · ${previewState.jumpNotice}`}
          {risk && ' · 路线经过危险格，请分段移动并留意伤害'}
          {leavesReach && ' · 离开近战范围可能触发借机攻击'}
        </p>}
      </div>
      {picked && <div className="movement-preview-actions">
        <button type="button" className="btn-gold" disabled={!!previewState?.disabledReason} onClick={onConfirm}>确认移动</button>
        <button type="button" className="btn-secondary" onClick={onCancel}>取消路线</button>
      </div>}
    </div>
  )
}

export default function IsoBattlefield({
  renderer: Renderer = IsoBattlefieldGrid, rendererProps, zoom = 1, previewMovement = false,
  onSelectTarget, onHelpTarget, onMoveTo, onAoeHover, onAoeLockCenter, onSelectProp, ...props
}) {
  const [selectedMove, setSelectedMove] = useState(null)
  const [hoveredMove, setHoveredMove] = useState(null)
  const confirming = useRef(false)
  const { currentTurnCharacterId, entityPositions, turnState, jumpMode, moveMode, helpMode, playerId,
    aoePreview, aoeHover, aoeLockedCenter } = props
  useEffect(() => {
    setSelectedMove(null)
    setHoveredMove(null)
  }, [moveMode, currentTurnCharacterId])
  const movementContext = JSON.stringify([moveMode, currentTurnCharacterId, entityPositions, turnState ?? {}, jumpMode])
  const picked = selectedMove?.context === movementContext ? selectedMove : null
  const hovered = hoveredMove?.context === movementContext ? hoveredMove : null
  const scene = buildCombatSceneViewModel(props, previewMovement && moveMode ? (picked || hovered) : null)
  const cancel = () => { setSelectedMove(null); setHoveredMove(null) }
  const activate = (cell, unit = cell.unit, propHit = false) => {
    if (cell.prop && !moveMode && !aoePreview && !helpMode && (!unit || propHit || cell.isWall) && onSelectProp) {
      onSelectProp(cell.prop.id)
      return
    }
    if (cell.isWall || (!unit && (!cell.interactive || cell.disabledReason))) return
    if (unit) {
      if (unit.canHelp) onHelpTarget?.(unit.id, unit.entity)
      else onSelectTarget?.(unit.id)
    } else if (aoePreview) {
      onAoeLockCenter?.(cell.key)
    } else if (moveMode && previewMovement) {
      setSelectedMove({ x: cell.x, y: cell.y, context: movementContext })
    } else if (moveMode) onMoveTo?.(cell.x, cell.y)
  }
  const hover = cell => {
    if (aoePreview && !aoeLockedCenter) onAoeHover?.(cell.key)
    if (moveMode && previewMovement && !cell.unit) setHoveredMove({ x: cell.x, y: cell.y, context: movementContext })
  }
  const leave = cell => {
    if (aoePreview && !aoeLockedCenter && aoeHover === cell.key) onAoeHover?.(null)
    if (previewMovement) setHoveredMove(null)
  }
  const confirm = async () => {
    if (confirming.current || !picked || scene.previewState?.disabledReason) return
    confirming.current = true
    cancel()
    try { await onMoveTo?.(picked.x, picked.y) } finally { confirming.current = false }
  }
  const boardProps = { scene, zoom, playerId, onActivate: activate, onHover: hover, onLeave: leave }
  return (
    <div className="battlefield-board">
      {previewMovement && moveMode && <MovementPreview scene={scene} picked={picked} onConfirm={confirm} onCancel={cancel} />}
      <Suspense fallback={<IsoBattlefieldGrid {...boardProps} />}>
        {createElement(Renderer, { ...boardProps, ...rendererProps })}
      </Suspense>
    </div>
  )
}
