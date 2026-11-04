import { useEffect, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import './WorldBanishmentSiteReview.css'

export default function WorldBanishmentSiteReview({ sessionId, userId, returnId, pending, disabled, onClose, onChanged, onCompleted, onFailed }) {
  const [view, setView] = useState(null), [placements, setPlacements] = useState({}), [selected, setSelected] = useState('')
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [message, setMessage] = useState('')
  const [allowPrivateRuling, setAllowPrivateRuling] = useState(false)
  const [allowLegacyRepair, setAllowLegacyRepair] = useState(false)
  const [alignFrame, setAlignFrame] = useState(false), [offset, setOffset] = useState({ x: 0, y: 0 })
  const alive = useRef(true), inFlight = useRef(false)
  const [recoveryOnly] = useState(Boolean(pending))
  useEffect(() => {
    alive.current = true
    if (returnId && !recoveryOnly) {
      gameApi.worldReturnSiteView(sessionId, returnId).then(fresh => {
        if (!alive.current) return
        setView(fresh)
        setPlacements(Object.fromEntries(fresh.occupants.map(item => [item.id, { position: item.previous_position, confirmed: false }])))
        setSelected(fresh.occupants[0]?.id || '')
      }).catch(problem => { if (alive.current) setError(problem.message) })
    }
    return () => { alive.current = false }
    // A pending command owns its original view and token until manually recovered.
  }, [sessionId, returnId, recoveryOnly])
  const change = (id, patch) => setPlacements(previous => ({ ...previous, [id]: { ...previous[id], ...patch } }))
  async function submit(recover = false) {
    if (inFlight.current || disabled) return
    inFlight.current = true; setBusy(true); setError('')
    try {
      const result = recover ? await gameApi.recoverWorldReturnSite(sessionId, userId, onChanged)
        : await gameApi.reviewWorldReturnSite(sessionId, userId, view,
          view.occupants.map(item => ({ id: item.id, ...placements[item.id] })), onChanged, allowPrivateRuling, allowLegacyRepair,
          alignFrame ? { ...offset, confirmed: true } : null)
      if (alive.current) { setMessage(result?.message || '原复核结果已确认。'); setView(null) }
      onCompleted?.(result)
    } catch (problem) {
      if (!returnId) onFailed?.(problem)
      if (alive.current) {
        setError(problem.message)
        if ([403, 404, 409].includes(problem.status)) setView(null)
      }
    } finally { inFlight.current = false; if (alive.current) setBusy(false) }
  }
  const blocked = disabled || busy || Boolean(pending)
  const complete = view && view.occupants.every(item => placements[item.id]?.confirmed)
  const alignmentValid = !alignFrame || Object.values(offset).every(value => Number.isInteger(value) && value >= -39 && value <= 39)
  const originOutside = view && (view.origin.x < 0 || view.origin.y < 0 || view.origin.x >= view.width || view.origin.y >= view.height)
  const occupied = new Map(Object.entries(placements).filter(([, value]) => value.position).map(([id, value]) => [`${value.position.x}_${value.position.y}`, id]))
  const walls = new Set(view?.blocked.map(point => `${point.x}_${point.y}`))
  return <section className="world-site-review" aria-label="主持者现场复核">
    <h4>主持者现场复核</h4>
    <p>逐个确认已知生物当前站位；已经走出原战场范围的，标为“范围外”。这是现场裁定，不会移动角色或推进时间。</p>
    <p>原地形和危险保持，返场落点由服务器选择最近空格。上次位置仅作参考，需要重新核实。</p>
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {pending && <div role="status"><p>上次现场复核尚未确认。请取回原结果后再处理返场。</p>
      <button type="button" disabled={disabled || busy} className="btn-gold" onClick={() => submit(true)}>取回现场复核结果</button></div>}
    {view && !pending && <>
      {view.source_frame && <div>
        <p>当前探索图为 {view.source_frame.width} × {view.source_frame.height} 格，原战场为 {view.width} × {view.height} 格。确认两张图的相对位置后，可以建立平移对齐。</p>
        <label><input type="checkbox" checked={alignFrame} disabled={blocked}
          onChange={event => setAlignFrame(event.target.checked)} />确认地图平移对齐（自订规则）</label>
        {alignFrame && <div className="world-site-coordinates">
          {['x', 'y'].map(axis => <label key={axis}>{axis === 'x' ? '横向偏移' : '纵向偏移'}
            <input type="number" aria-label={axis === 'x' ? '地图横向偏移格数' : '地图纵向偏移格数'} min={-39} max={39}
              value={offset[axis]} disabled={blocked} onChange={event => setOffset(previous => ({ ...previous, [axis]: event.target.value === '' ? '' : Number(event.target.value) }))} /></label>)}
        </div>}
        <p>填写当前图左上角相对原图左上角的偏移格数：向右、向下为正，向左、向上为负。例如横4纵3，会把当前图横3纵3对应到原图横7纵6。每格五尺，不缩放或旋转。</p>
        <p>下方仍按原图复核公开人物。服务器保存原坐标和高度，并校验对齐后的占位冲突；隐藏人物不会显示。此次对齐保存后不可通过重试改变。</p>
      </div>}
      <label>图上复核对象<select aria-label="选择要复核的生物" value={selected} disabled={blocked} onChange={event => setSelected(event.target.value)}>
        {view.occupants.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <p>横向 {view.width} 格、纵向 {view.height} 格，每格五尺。{originOutside
        ? `旧记录的原返场起点位于图外（横${view.origin.x + 1}、纵${view.origin.y + 1}）。原坐标保持，服务器按它选择图内最近可用格。`
        : '★ 是原返场起点。'}可左右滚动场地图，也可直接填写格号。</p>
      <div className="world-site-map-scroll" tabIndex={0} aria-label="原场地占位图，可横向滚动">
        <div className="world-site-map" style={{ gridTemplateColumns: `repeat(${view.width}, 32px)` }}>
          {Array.from({ length: view.width * view.height }, (_, index) => {
            const x = index % view.width, y = Math.floor(index / view.width), key = `${x}_${y}`
            const wall = walls.has(key), owner = occupied.get(key), origin = view.origin.x === x && view.origin.y === y
            return <button type="button" key={key} className={wall ? 'blocked' : owner ? 'occupied' : ''}
              aria-label={`横${x + 1}纵${y + 1}${wall ? '，不可用' : origin ? '，原返场起点' : ''}`}
              disabled={blocked || wall || !selected || Boolean(owner && owner !== selected)}
              onClick={() => change(selected, { position: { x, y }, confirmed: true })}>{wall ? '■' : owner ? '●' : origin ? '★' : '·'}</button>
          })}
        </div>
      </div>
      <ul aria-label="逐一复核站位">
        {view.occupants.map(item => {
          const value = placements[item.id] || { position: null, confirmed: false }
          return <li key={item.id}><strong>{item.name}</strong>
            <label><input type="checkbox" checked={!value.position} disabled={blocked}
              onChange={event => change(item.id, { position: event.target.checked ? null : { x: 0, y: 0 }, confirmed: false })} />范围外</label>
            {value.position && <div className="world-site-coordinates">
              {['x', 'y'].map(axis => <label key={axis}>{axis === 'x' ? '横' : '纵'}
                <input type="number" aria-label={`${item.name}${axis === 'x' ? '横' : '纵'}格号`} min={1} max={axis === 'x' ? view.width : view.height}
                  value={value.position[axis] + 1} disabled={blocked} onChange={event => change(item.id, {
                    position: { ...value.position, [axis]: Number(event.target.value) - 1 }, confirmed: false })} /></label>)}
            </div>}
            <label><input type="checkbox" checked={value.confirmed} disabled={blocked}
              onChange={event => change(item.id, { confirmed: event.target.checked })} />已核实{item.name}的位置</label>
          </li>
        })}
      </ul>
      <label><input type="checkbox" checked={allowPrivateRuling} disabled={blocked}
        onChange={event => setAllowPrivateRuling(event.target.checked)} />允许一次私有站位裁定（自订规则）</label>
      <p>若隐藏人物从未记录位置，或旧站位已因旅行、世界事件等失效，允许服务器在原场地可用格内裁定本次站位。
        旧记录保留，本次结果永久保存，重试不重抽；仍有效的站位、原返场起点、障碍和危险保持不变。隐藏人物不会在此展示。</p>
      <p>仍可信的高度坐标会保留，并按平面投影保守占格；不会重新摆放有效的隐藏站位。</p>
      <label><input type="checkbox" checked={allowLegacyRepair} disabled={blocked}
        onChange={event => setAllowLegacyRepair(event.target.checked)} />允许一次旧档占位修复（兼容规则）</label>
      <p>仅在旧占位已失去人物身份关联时，将其保留为只读历史，并按当前能识别的人物重新复核。
        无法恢复已丢失的身份；如需为隐藏人物建立站位，还须勾选上方私有站位裁定。原返场起点和危险保留，重试不重复修复。</p>
      <button type="button" className="btn-gold" disabled={blocked || !complete || !alignmentValid} onClick={() => submit()}>保存现场复核</button>
    </>}
    {!pending && <button type="button" className="btn-ghost" disabled={busy} onClick={onClose}>关闭现场复核</button>}
  </section>
}
