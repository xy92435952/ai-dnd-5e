import { useEffect, useLayoutEffect, useRef } from 'react'
import { createDioramaSceneEngine } from '../../utils/dioramaSceneEngine'
import '../../styles/diorama-battlefield.css'

function placeButton(project, button) {
  const { x, y, height } = button.dataset
  const pos = project(Number(x), Number(height), Number(y))
  button.style.left = `${Math.max(.018, Math.min(.982, pos.x)) * 100}%`
  button.style.top = `${Math.max(.018, Math.min(.982, pos.y)) * 100}%`
}

function SemanticCell({ cell, onActivate, onFocus, onBlur }) {
  const disabled = !cell.interactive || Boolean(cell.disabledReason)
  return (
    <button type="button" className="diorama-semantic-cell"
      data-grid-key={cell.key} data-x={cell.x} data-y={cell.y} data-height={cell.unit?.surfaceY ?? cell.surfaceY}
      data-entity-id={cell.unit?.id}
      aria-label={cell.disabledReason || cell.ariaLabel || cell.title || `地格 ${cell.x}, ${cell.y}`}
      aria-disabled={disabled}
      tabIndex={disabled ? -1 : 0}
      onFocus={event => onFocus(event, cell)} onBlur={() => onBlur(cell)}
      onClick={() => { if (!disabled) onActivate(cell) }}>
      {cell.title || cell.disabledReason || `${cell.x}, ${cell.y}`}
    </button>
  )
}

export default function DioramaBattlefield({
  scene, miniatureMode = scene.miniatureMode, zoom = 1, theme = 'dungeon', environment, resetViewKey = 0, onActivate, onHover, onLeave,
  rendererFactory, artwork, webGlTier, onUnavailable, loadMiniature,
}) {
  const hostRef = useRef(null)
  const canvasRef = useRef(null)
  const engineRef = useRef(null)
  const focusedButton = useRef(null)
  const hoveredCell = useRef(null)
  const dragging = useRef(null)
  const suppressClick = useRef(false)
  const onFailureRef = useRef(onUnavailable)
  useLayoutEffect(() => { onFailureRef.current = onUnavailable }, [onUnavailable])

  useLayoutEffect(() => {
    const canvas = canvasRef.current
    const host = hostRef.current
    if (!canvas || !host) return undefined
    let engine
    try {
      engine = createDioramaSceneEngine({
        canvas, rendererFactory, artwork, webGlTier, loadMiniature,
        reducedMotion: globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false,
        onFrame(project) {
          if (focusedButton.current) placeButton(project, focusedButton.current)
        },
        onError: () => onFailureRef.current?.(),
      })
    } catch {
      onFailureRef.current?.()
      return undefined
    }
    engineRef.current = engine
    const resize = () => {
      const { width, height } = canvas.getBoundingClientRect()
      engine.resize(width, height)
    }
    const loseContext = event => { event.preventDefault(); onFailureRef.current?.() }
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(resize) : null
    observer?.observe(host)
    window.addEventListener('resize', resize)
    canvas.addEventListener('webglcontextlost', loseContext)
    resize()
    return () => {
      engineRef.current = null
      observer?.disconnect()
      window.removeEventListener('resize', resize)
      canvas.removeEventListener('webglcontextlost', loseContext)
      engine.dispose()
    }
  }, [rendererFactory, artwork, loadMiniature, webGlTier])

  useLayoutEffect(() => {
    try { engineRef.current?.setModel(scene, { theme, environment, zoom, miniatureMode }) }
    catch { onFailureRef.current?.() }
  }, [rendererFactory, artwork, loadMiniature, webGlTier, scene, theme, environment, zoom, miniatureMode])

  useEffect(() => { engineRef.current?.resetOrbit() }, [resetViewKey])

  function hit(event) {
    const result = engineRef.current?.pick(event.clientX, event.clientY)
    const unit = result?.unitId ? scene.units.find(item => item.id === result.unitId) : null
    const key = unit ? `${unit.x}_${unit.y}` : result?.gridKey
    return { cell: scene.cells.find(item => item.key === key), unit, propHit: Boolean(result?.propId) }
  }

  function clearHover() {
    if (!hoveredCell.current) return
    onLeave?.(hoveredCell.current)
    hoveredCell.current = null
  }

  function handlePointerMove(event) {
    if (dragging.current) {
      const { x, y } = dragging.current
      engineRef.current?.orbit(event.clientX - x, event.clientY - y)
      dragging.current = { x: event.clientX, y: event.clientY }
      return
    }
    const { cell } = hit(event)
    if (cell?.key === hoveredCell.current?.key) return
    clearHover()
    if (cell) {
      hoveredCell.current = cell
      onHover?.(cell)
    }
  }

  function handlePointerDown(event) {
    if (event.button !== 2 && !(event.button === 0 && event.altKey)) {
      suppressClick.current = false
      return
    }
    event.preventDefault()
    suppressClick.current = true
    dragging.current = { x: event.clientX, y: event.clientY }
    event.currentTarget.setPointerCapture?.(event.pointerId)
    clearHover()
  }

  function handleClick(event) {
    if (suppressClick.current) return
    const { cell, unit, propHit } = hit(event)
    if (cell) onActivate?.(cell, unit || undefined, propHit)
  }

  return (
    <div className="diorama-battlefield" ref={hostRef} style={{ '--diorama-aspect': scene.viewWidth / (scene.viewHeight * .86 + 3) }}
      role="region" aria-label="2.5D 战场沙盘" data-battlefield-renderer="diorama">
      <canvas ref={canvasRef} aria-hidden="true"
        onPointerDown={handlePointerDown} onPointerMove={handlePointerMove} onPointerLeave={clearHover}
        onPointerUp={() => { dragging.current = null }} onPointerCancel={() => { dragging.current = null }}
        onLostPointerCapture={() => { dragging.current = null }}
        onContextMenu={event => event.preventDefault()} onClick={handleClick} />
      <div className="diorama-semantic-grid" role="group" aria-label="沙盘地格">
        {scene.cells.map(cell => <SemanticCell key={cell.key} cell={cell} onActivate={onActivate}
          onFocus={(event, focusedCell) => {
            focusedButton.current = event.currentTarget
            if (engineRef.current) placeButton(engineRef.current.project, event.currentTarget)
            onHover?.(focusedCell)
          }}
          onBlur={blurredCell => { focusedButton.current = null; onLeave?.(blurredCell) }} />)}
        {scene.units.filter(unit => !scene.cells.some(cell => cell.unit?.id === unit.id)).map(unit => {
          const cell = scene.cells.find(item => item.x === unit.x && item.y === unit.y)
          return <button type="button" key={unit.id} className="diorama-semantic-cell" data-entity-id={unit.id}
            data-x={unit.x} data-y={unit.y} data-height={unit.surfaceY}
            aria-label={`${unit.canHelp ? (unit.waking ? '唤醒' : '协助') : '选择'} ${unit.name}`}
            disabled={cell.isWall}
            onFocus={event => { focusedButton.current = event.currentTarget }}
            onBlur={() => { focusedButton.current = null }}
            onClick={() => onActivate?.(cell, unit)}>{unit.name}</button>
        })}
      </div>
    </div>
  )
}
