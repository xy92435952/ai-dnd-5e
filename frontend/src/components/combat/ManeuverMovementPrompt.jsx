import { useId, useRef, useState } from 'react'
import { gameApi } from '../../api/client'
import { formatCombatError } from '../../utils/combatErrors'
import './ManeuverMovementPrompt.css'

const directions = [[-1, -1, '↖', '左上'], [0, -1, '↑', '上'], [1, -1, '↗', '右上'],
  [-1, 0, '←', '左'], [0, 0, '●', '当前格'], [1, 0, '→', '右'],
  [-1, 1, '↙', '左下'], [0, 1, '↓', '下'], [1, 1, '↘', '右下']]

export default function ManeuverMovementPrompt({ prompt, combat, onReact, onCancel, retryPending, busy, error }) {
  const id = useId()
  const [path, setPath] = useState([])
  const [standUp, setStandUp] = useState(false)
  const [evasive, setEvasive] = useState(false)
  const [preview, setPreview] = useState(null)
  const [checking, setChecking] = useState(false)
  const [routeError, setRouteError] = useState('')
  const origin = combat?.entity_positions?.[prompt.reactor_character_id] || prompt.from
  const position = path.at(-1) || origin
  const stamp = JSON.stringify([path, standUp, evasive, combat?.combat_revision, origin])
  const currentStamp = useRef(stamp)
  currentStamp.current = stamp
  const validated = preview?.stamp === stamp ? preview.result : null
  const disabled = busy || checking || retryPending
  const cancelled = prompt.cancellation_reason === 'participant_absent'
  const options = { maneuver_move_path: path, maneuver_stand_up: standUp,
    ...(evasive ? { evasive_footwork: true } : {}),
    pending_reaction_id: prompt.pending_reaction_id, combat_id: prompt.combat_id }

  async function checkRoute() {
    if (disabled || cancelled) return
    setChecking(true)
    setRouteError('')
    try {
      const result = await gameApi.previewReactionMove(prompt.session_id, {
        ...options, reaction_type: 'maneuver_move', character_id: prompt.reactor_character_id, target_id: prompt.target_id,
      })
      if (currentStamp.current === stamp) setPreview({ stamp, result })
    } catch (failure) {
      if (currentStamp.current === stamp) { setPreview(null); setRouteError(formatCombatError(failure)) }
    } finally { setChecking(false) }
  }

  return <div className="reaction-prompt-layer" role="dialog" aria-modal="true" aria-labelledby={`${id}-title`}>
    <section className="reaction-prompt-card maneuver-movement-card">
      <header><h2 id={`${id}-title`}>机动攻击：选择移动路线</h2><p>{prompt.context}</p></header>
      <p>可用额度：{validated?.budget_ft ?? prompt.budget_ft} 尺 · 每格 5 尺 · 普通移动额度保持不变</p>
      {error && <p role="alert">{error}</p>}
      {routeError && <p role="alert">{routeError}</p>}
      {retryPending ? <div role="status">
        上次移动尚未确认。重试会取回原路线的结果，不会再次消耗反应。
        <button className="btn-gold" disabled={busy} onClick={() => onReact()}>重试上次移动</button>
      </div> : cancelled ? <p role="status">受益角色已离场，本次移动取消；已结算伤害和已付成本保留。</p> : <>
        <div className="maneuver-movement-layout">
          <RouteMap combat={combat} origin={origin} position={position} path={path} actorId={prompt.reactor_character_id} />
          <div>
            <p>路线终点：({position.x}, {position.y})</p>
            <div className="maneuver-direction-pad" role="group" aria-label="逐格添加路线">
              {directions.map(([dx, dy, arrow, label]) => <button key={label} type="button" className="btn-ghost"
                aria-label={dx || dy ? `向${label}走一格` : label}
                disabled={disabled || !(dx || dy) || path.length >= 240}
                onClick={() => { setPath([...path, { x: position.x + dx, y: position.y + dy }]); setRouteError('') }}>{arrow}</button>)}
            </div>
            <button className="btn-ghost" disabled={disabled || !path.length} onClick={() => setPath(path.slice(0, -1))}>撤销一步</button>
            <button className="btn-ghost" disabled={disabled || !path.length} onClick={() => setPath([])}>重置路线</button>
          </div>
        </div>
        <p className="maneuver-route-description">路线：起点 ({origin.x}, {origin.y}){path.map((p, i) => <span key={i}> → ({p.x}, {p.y})</span>)}</p>
        <label><input type="checkbox" disabled={disabled} checked={standUp} onChange={event => setStandUp(event.target.checked)} />
          若倒地，先起身（消耗半速，本次将没有剩余移动额度）</label>
        <p role="status">{validated ? `路线有效：消耗 ${validated.cost_ft} / ${validated.budget_ft} 尺。` : '先选择路线，再检查通行与移动消耗。'}</p>
        {prompt.evasive_footwork_available && <label>
          <input type="checkbox" disabled={disabled} checked={evasive} onChange={event => setEvasive(event.target.checked)} />
          本次移动使用闪避步法（额外消耗1枚优势骰，AC加值在停步时结束）
        </label>}
        <p>路线检查不会掷骰或消耗反应。确认后逐格结算；途中受阻或失去行动能力会停步。</p>
        <div className="maneuver-movement-actions">
          <button className="btn-ghost" disabled={disabled || (!path.length && !standUp)} onClick={checkRoute}>{checking ? '检查中…' : '检查路线'}</button>
          <button className="btn-gold" disabled={disabled || !validated || (!path.length && !validated.stand_up)}
            onClick={() => onReact('maneuver_move', prompt.target_id, prompt.reactor_character_id, options)}>消耗反应并移动</button>
        </div>
      </>}
      <button className="btn-ghost reaction-prompt-decline" disabled={disabled} onClick={() => onCancel?.(prompt)}>{cancelled ? '结束已取消的移动' : '放弃移动，保留反应'}</button>
    </section>
  </div>
}

function RouteMap({ combat, origin, position, path, actorId }) {
  const coordinates = [origin, ...path]
  const names = Object.fromEntries((combat?.turn_order || []).map(entry => [entry.character_id, entry.name]))
  const left = position.x - 4, top = position.y - 4
  const point = p => `${(p.x - left) * 30 + 15},${(p.y - top) * 30 + 15}`
  return <figure className="maneuver-route-map">
    <svg viewBox="0 0 270 270" role="img" aria-label="移动路线地图：金线为路线，金点为自己，红点为其他战斗角色">
      {Array.from({ length: 81 }, (_, index) => {
        const x = left + index % 9, y = top + Math.floor(index / 9)
        const cell = combat?.grid_data?.[`${x}_${y}`]
        const terrain = typeof cell === 'string' ? cell : cell?.terrain || cell?.type || ''
        const wall = ['wall', 'blocked', 'total_cover'].includes(terrain)
        return <rect key={index} x={index % 9 * 30} y={Math.floor(index / 9) * 30} width="30" height="30"
          className={wall ? 'route-wall' : terrain ? 'route-terrain' : 'route-floor'}><title>({x}, {y}){wall ? '：障碍' : terrain ? '：地形' : ''}</title></rect>
      })}
      <polyline points={coordinates.map(point).join(' ')} className="route-line" />
      {Object.entries(combat?.entity_positions || { [actorId]: origin }).map(([key, p]) => <g key={key}>
        <circle cx={(p.x - left) * 30 + 15} cy={(p.y - top) * 30 + 15} r="7" className={key === actorId ? 'route-self' : 'route-unit'}><title>{names[key] || key}</title></circle>
      </g>)}
      <circle cx="135" cy="135" r="10" className="route-destination" />
    </svg>
    <figcaption>金线：路线 · 圆环：终点 · 灰格：障碍 · 棕格：地形</figcaption>
  </figure>
}
