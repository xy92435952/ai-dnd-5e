import { lazy, useCallback, useEffect, useRef, useState } from 'react'
import { getCameraWindow } from '../../utils/combat'
import '../../styles/ui-completion.css'
import IsoBattlefield from './IsoBattlefield'
import TargetCard from './TargetCard'
import CombatOutcomeOverlay from './CombatOutcomeOverlay'
import CombatTacticalContextPanel from './CombatTacticalContextPanel'
import BattlefieldLegend from './BattlefieldLegend'
import { detectWebGlTier, readCombatMiniatureMode, readCombatRendererMode, saveCombatMiniatureMode, saveCombatRendererMode } from '../../utils/combatRendererMode'
import '../../styles/diorama-battlefield.css'

const DioramaBattlefield = lazy(() => import('./DioramaBattlefield'))

export default function CombatStage({
  sessionId,
  theme = 'dungeon',
  environment,
  encounterResult,
  feedback,
  viewWidth,
  viewHeight,
  cam,
  gridWidth = 20,
  gridHeight = 12,
  walls,
  hazards,
  objectives,
  terrainDetails,
  interactiveProps,
  selectedPropId,
  onSelectProp,
  propPanel,
  parleyControls,
  tacticalContext,
  entityPositions,
  entities,
  tokenLabels = {},
  selectedTarget,
  selectedTargetEntity,
  currentTurnCharacterId,
  threatCells,
  aoeCells,
  moveMode,
  evasiveAvailable = false,
  readyMove = false,
  helpMode,
  aoePreview,
  aoeHover,
  aoeLockedCenter,
  playerId,
  turnState,
  prediction,
  canInspectTarget,
  inspectBusy,
  floats,
  combatOver,
  recoverableThrownWeapons,
  recoveredThrownWeapons,
  isRecoveringThrownWeapons,
  thrownRecoveryError,
  onSelectTarget,
  onInspectTarget,
  onHelpTarget,
  onMoveTo,
  onAoeHover,
  onAoeLockCenter,
  onReturn,
  onRecoverThrownWeapons,
  webGlSupport,
  dioramaRendererFactory,
  dioramaArtwork,
}) {
  const [webGlTier] = useState(() => {
    if (webGlSupport !== undefined) return webGlSupport ? 'hardware' : 'none'
    const tier = detectWebGlTier()
    return tier === 'none' && dioramaRendererFactory ? 'hardware' : tier
  })
  const [miniatureMode, setMiniatureMode] = useState(readCombatMiniatureMode)
  const [preferredRenderer, setPreferredRenderer] = useState(() => readCombatRendererMode(webGlTier !== 'none'))
  const [webGlFailed, setWebGlFailed] = useState(false)
  const [resetViewKey, setResetViewKey] = useState(0)
  const canRenderDiorama = (webGlSupport ?? (webGlTier !== 'none')) && !webGlFailed
  const renderDiorama = canRenderDiorama && preferredRenderer === 'diorama'
  const onWebGlFailure = useCallback(() => setWebGlFailed(true), [])
  const changeRenderer = mode => {
    setPreferredRenderer(mode)
    saveCombatRendererMode(mode)
  }
  const [focus, setFocus] = useState(null)
  const [evasiveChoice, setEvasiveChoice] = useState(null)
  const [jumpChoice, setJumpChoice] = useState(null)
  const jumpProfile = entities?.[playerId]?.derived?.jump
  const jumpMode = !readyMove && playerId && jumpChoice?.actorId === playerId ? jumpChoice.mode : null
  const useEvasive = evasiveAvailable && evasiveChoice === playerId
  const moveTo = (x, y) => {
    setEvasiveChoice(null)
    const options = { ...(useEvasive ? { evasiveFootwork: true } : {}), ...(jumpMode ? { jumpMode } : {}) }
    return Object.keys(options).length ? onMoveTo?.(x, y, options) : onMoveTo?.(x, y)
  }
  const [manualCamera, setManualCamera] = useState(null)
  const [zoom, setZoom] = useState(1)
  const [locateRequest, setLocateRequest] = useState(0)
  const stageRef = useRef(null)
  const focusedId = focus === 'target' ? selectedTarget : focus === 'turn' ? currentTurnCharacterId : playerId
  const focusedPos = entityPositions?.[focusedId]
  const autoCam = focus && focusedPos ? getCameraWindow({ playerPos: focusedPos, totalWidth: gridWidth, totalHeight: gridHeight, viewWidth, viewHeight }) : cam
  const camera = manualCamera || autoCam
  const locate = (kind) => { setFocus(kind); setManualCamera(null); setLocateRequest(value => value + 1) }
  const focusX = focusedPos?.x
  const focusY = focusedPos?.y
  useEffect(() => {
    if (!locateRequest || manualCamera || focusX == null || focusY == null) return
    // The camera window itself can scroll horizontally on a narrow screen.
    stageRef.current?.querySelector(`[data-grid-key="${focusX}_${focusY}"]`)?.scrollIntoView?.({ block: 'center', inline: 'center' })
  }, [locateRequest, manualCamera, focusX, focusY, zoom, renderDiorama])
  const pan = (dx, dy) => setManualCamera({ x0: Math.max(0, Math.min(gridWidth - viewWidth, camera.x0 + dx)), y0: Math.max(0, Math.min(gridHeight - viewHeight, camera.y0 + dy)) })
  const stageClassName = tacticalContext?.hasContext ? 'combat-stage has-tactical-context' : 'combat-stage'

  return (
    <div className={`${stageClassName} token-stage battlefield-theme-${['mine', 'forest', 'ruins'].includes(theme) ? theme : 'dungeon'}`} id="combat-battlefield" ref={stageRef}>
      <a className="token-skip-link" href="#combat-command-hud">前往操作栏 ↓</a>
      <div className="combat-stage-wash" aria-hidden="true" />
      <div className="battlefield-toolbar" role="group" aria-label="战场视野">
        <button type="button" onClick={() => locate('actor')} disabled={!entityPositions?.[playerId]}>定位我的角色</button>
        <button type="button" className="battlefield-primary-target" onClick={() => locate('target')} disabled={!entityPositions?.[selectedTarget]}>定位目标</button>
        <button type="button" onClick={() => setZoom(value => Math.max(.8, Math.round((value - .2) * 10) / 10))} disabled={zoom <= .8} aria-label="缩小战场">−</button>
        <output aria-label="战场缩放">{Math.round(zoom * 100)}%</output>
        <button type="button" onClick={() => setZoom(value => Math.min(1.6, Math.round((value + .2) * 10) / 10))} disabled={zoom >= 1.6} aria-label="放大战场">＋</button>
        <details className="battlefield-view-more"><summary>更多视野</summary><div className="battlefield-view-options">
        <button type="button" className="battlefield-mobile-target" onClick={() => locate('target')} disabled={!entityPositions?.[selectedTarget]}>定位选中目标</button>
        <button type="button" onClick={() => locate('turn')} disabled={!entityPositions?.[currentTurnCharacterId]}>当前回合</button>
        <button type="button" onClick={() => pan(-3, 0)} disabled={camera.x0 <= 0} aria-label="向左查看战场">←</button>
        <button type="button" onClick={() => pan(0, -3)} disabled={camera.y0 <= 0} aria-label="向上查看战场">↑</button>
        <button type="button" onClick={() => pan(0, 3)} disabled={camera.y0 >= gridHeight - viewHeight} aria-label="向下查看战场">↓</button>
        <button type="button" onClick={() => pan(3, 0)} disabled={camera.x0 >= gridWidth - viewWidth} aria-label="向右查看战场">→</button>
        <button type="button" onClick={() => { locate('actor'); setZoom(1); setResetViewKey(key => key + 1) }}>恢复视野</button>
        <span className="battlefield-coordinates" aria-live="polite">横向 {camera.x0 + 1}–{camera.x0 + viewWidth} · 纵向 {camera.y0 + 1}–{camera.y0 + viewHeight}</span>
        </div></details>
        <div className="battlefield-renderer-choice" role="group" aria-label="战场渲染模式">
          <button type="button" aria-pressed={renderDiorama} disabled={!canRenderDiorama}
            title={!canRenderDiorama ? '当前设备无法使用 WebGL 沙盘' : undefined}
            onClick={() => changeRenderer('diorama')}>2.5D 沙盘</button>
          <button type="button" aria-pressed={!renderDiorama} onClick={() => changeRenderer('grid')}>2D 平面</button>
          {renderDiorama && <label className="battlefield-miniature-choice">棋子
            <select aria-label="棋子模式" value={miniatureMode} onChange={event => {
              setMiniatureMode(event.target.value)
              saveCombatMiniatureMode(event.target.value)
            }}>
              <option value="hybrid">优先 3D</option>
              <option value="mixed">混排</option>
              <option value="standee">2.5D 立牌</option>
            </select>
          </label>}
        </div>
      </div>

      <CombatTacticalContextPanel context={tacticalContext} />
      {turnState?.jump_in_flight && <p className="battlefield-toolbar" role="status">
        跳远途中暂停：已跃过 {turnState.jump_in_flight.distance_feet} 尺。当前棋子表示空中位置的投影，等待反应结算后继续。
      </p>}
      {moveMode && !readyMove && jumpProfile && <div className="battlefield-toolbar battlefield-jump-controls">
        <label>移动方式 <select aria-label="移动方式" value={jumpMode || 'walk'} disabled={inspectBusy}
          onChange={event => setJumpChoice({ actorId: playerId, mode: event.target.value === 'walk' ? null : event.target.value })}>
          <option value="walk">步行</option>
          <option value="standing">立定跳远 · 最远 {jumpProfile.standing_long_jump_feet} 尺</option>
          <option value="running">助跑跳远 · 最远 {jumpProfile.running_long_jump_feet} 尺</option>
        </select></label>
        {jumpMode && <span className="battlefield-jump-note">
          {jumpMode === 'running' ? '先助跑10尺，计入移动力。' : '从当前位置直接起跳。'}
          助跑或落脚碰到落差时，按实际高度判定坠落。
        </span>}
      </div>}
      {moveMode && readyMove && <p className="battlefield-toolbar" role="status">
        选择准备移动的目的地：现在消耗动作，选定目标移动时自动使用反应；独立计算速度，不扣普通移动力。倒伏时先起身。
      </p>}
      {moveMode && evasiveAvailable && <label className="battlefield-toolbar">
        <input type="checkbox" checked={useEvasive} disabled={inspectBusy}
          onChange={event => setEvasiveChoice(event.target.checked ? playerId : null)} />
        {readyMove ? '准备移动触发时使用闪避步法（届时支付1枚优势骰；未触发不扣骰）' : '下次移动使用闪避步法（1枚优势骰；仅移动期间提升AC，停步即结束）'}
      </label>}
      <IsoBattlefield
        miniatureMode={miniatureMode}
        feedback={feedback}
        interactiveProps={interactiveProps}
        selectedPropId={selectedPropId}
        onSelectProp={onSelectProp}
        renderer={renderDiorama ? DioramaBattlefield : undefined}
        rendererProps={renderDiorama ? {
          theme, environment, resetViewKey, webGlTier, rendererFactory: dioramaRendererFactory, artwork: dioramaArtwork, onUnavailable: onWebGlFailure,
        } : undefined}
        previewMovement
        jumpMode={jumpMode}
        viewWidth={viewWidth}
        viewHeight={viewHeight}
        cam={camera}
        zoom={zoom}
        walls={walls}
        hazards={hazards}
        objectives={objectives}
        terrainDetails={terrainDetails}
        entityPositions={entityPositions}
        entities={entities}
        tokenLabels={tokenLabels}
        selectedTarget={selectedTarget}
        prediction={prediction}
        currentTurnCharacterId={currentTurnCharacterId}
        threatCells={threatCells}
        aoeCells={aoeCells}
        moveMode={moveMode}
        helpMode={helpMode}
        aoePreview={aoePreview}
        aoeHover={aoeHover}
        aoeLockedCenter={aoeLockedCenter}
        playerId={playerId}
        turnState={turnState}
        onSelectTarget={onSelectTarget}
        onHelpTarget={onHelpTarget}
        onMoveTo={moveTo}
        onAoeHover={onAoeHover}
        onAoeLockCenter={onAoeLockCenter}
      />

      {feedback && <div key={feedback.id} className={`battle-action-feedback feedback-${feedback.kind}`}
        role="status">{feedback.text}</div>}

      <BattlefieldLegend
        showTokens
        walls={walls}
        hazards={hazards}
        terrainDetails={terrainDetails}
        objectives={objectives}
        threatCells={threatCells}
        aoeCells={aoeCells}
        moveMode={moveMode}
        helpMode={helpMode}
        aoePreview={aoePreview}
        aoeLockedCenter={aoeLockedCenter}
        prediction={prediction}
      />

      {!moveMode && (propPanel || <TargetCard
        entity={selectedTargetEntity}
        tokenLabel={tokenLabels[selectedTarget]}
        prediction={prediction}
        canInspect={canInspectTarget}
        inspectBusy={inspectBusy}
        onInspect={onInspectTarget}
        tacticalActions={parleyControls}
      />)}

      {floats.map(f => (
        <span
          key={f.id}
          className={`float-text ${f.kind}`}
          style={{
            '--combat-float-x': `${f.x}%`,
            '--combat-float-y': `${f.y}%`,
          }}
        >
          {f.val}
        </span>
      ))}

      <CombatOutcomeOverlay
        sessionId={sessionId}
        combatOver={combatOver}
        encounterResult={encounterResult}
        recoverableThrownWeapons={recoverableThrownWeapons}
        recoveredThrownWeapons={recoveredThrownWeapons}
        isRecoveringThrownWeapons={isRecoveringThrownWeapons}
        recoveryError={thrownRecoveryError}
        onRecoverThrownWeapons={onRecoverThrownWeapons}
        onReturn={onReturn}
      />
    </div>
  )
}
