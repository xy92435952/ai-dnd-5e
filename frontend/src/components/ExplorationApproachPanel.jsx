import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { gameApi } from '../api/client'
import './ExplorationApproachPanel.css'

const subscribe = callback => {
  window.addEventListener('exploration-approach-change', callback)
  return () => window.removeEventListener('exploration-approach-change', callback)
}
const recoveryLabel = pending => {
  try {
    const mode = JSON.parse(pending)?.operation
    if (mode === 'wake') return '取回唤醒结果'
    if (mode === 'collect_part' || mode === 'collect_ground') return '取回拾取结果'
  } catch { /* An old pending route uses the default recovery label. */ }
  return '取回移动结果'
}

export default function ExplorationApproachPanel({ sessionId, characterId, userId, revision, disabled = false, onChanged }) {
  const [view, setView] = useState(null), [mode, setMode] = useState('walk')
  const [error, setError] = useState(''), [result, setResult] = useState(null), [busy, setBusy] = useState(false)
  const sequence = useRef(0), alive = useRef(true), inFlight = useRef(false), changed = useRef(onChanged)
  changed.current = onChanged
  const pending = useSyncExternalStore(subscribe, () => gameApi.pendingApproach?.(sessionId, characterId, userId) || null)
  const accept = useCallback(fresh => setView(previous => previous && fresh &&
    Number(previous.session_revision) > Number(fresh.session_revision) ? previous : fresh), [])
  const refresh = useCallback(async (offset = 0) => {
    const token = ++sequence.current
    try {
      const fresh = await gameApi.approachView(sessionId, characterId, mode, offset)
      if (alive.current && token === sequence.current) { accept(fresh); setError('') }
    } catch (problem) {
      if (alive.current && token === sequence.current) {
        if ([403, 404].includes(problem.status)) setView(null)
        setError(problem.message)
      }
    }
  }, [sessionId, characterId, mode, accept])
  useEffect(() => {
    alive.current = true
    if (sessionId && characterId && userId) refresh()
    return () => { alive.current = false; sequence.current += 1 }
  }, [sessionId, characterId, userId, revision, refresh])
  async function approach(target, operation = 'approach') {
    if (inFlight.current || disabled) return
    inFlight.current = true
    setBusy(true); setError(''); sequence.current += 1
    try {
      const response = target
        ? await gameApi.approachTarget(sessionId, characterId, userId, target, mode, ...(operation === 'approach' ? [] : [operation]))
        : await gameApi.recoverApproach(sessionId, characterId, userId)
      if (!alive.current) return
      accept(response.view); setResult(response.result || null)
      if (response.view) setMode(response.view.mode)
      await changed.current?.()
    } catch (problem) {
      if (alive.current) {
        setError(problem.message)
        if (problem.status >= 400 && problem.status < 500 && ![408, 429].includes(problem.status)) {
          await refresh()
          if (alive.current) setError(problem.message)
        }
      }
    } finally {
      inFlight.current = false
      if (alive.current) setBusy(false)
    }
  }
  if (!characterId || !userId || (!view?.available && !pending && !error)) return null
  const blocked = disabled || busy || Boolean(pending)
  return <details className="approach-panel panel" open={pending || result ? true : undefined}>
    <summary>场景走位 · 靠近物件与同伴</summary>
    <div className="approach-content">
      <p>按当前速度沿可行路线靠近，每次推进 6 秒；到达触及范围就停下。不会穿墙、冲刺或改变高度。</p>
      {view?.continuing_cast && <p>移动时继续原施法；完成时仍需触及原目标。达到施法时限后，请先确认结果。</p>}
      {error && <p role="alert">{error}</p>}
      {pending && <div role="status">上次场景操作尚未确认，取回原结果不会再次执行或计时。
        <button type="button" className="btn-gold" disabled={disabled || busy} onClick={() => approach()}>{recoveryLabel(pending)}</button>
      </div>}
      {result && <p role="status">{result.narration}{result.elapsed_seconds > 0 ? ` 已经过 ${result.elapsed_seconds} 秒。` : ''}</p>}
      <label>移动方式 <select aria-label="探索移动方式" value={mode} disabled={blocked} onChange={event => setMode(event.target.value)}>
        <option value="walk">步行（倒地时先起身）</option><option value="crawl">匍匐（保持倒地）</option>
      </select></label>
      {view?.stands_up && <p>这一步会先起身，消耗一半速度。</p>}
      {mode === 'crawl' && <p>匍匐每尺多消耗一尺移动力，困难地形另计；结束后保持倒地。</p>}
      {view?.disabled_reason && <p role="status">{view.disabled_reason}</p>}
      <ul aria-label="可以靠近的目标">
        {(view?.targets || []).map(item => <li key={`${item.target.kind}:${item.target.id}`}>
          <div><strong>{item.name}</strong><small>{item.within_touch ? '已在触及范围，无需移动。' : item.blocked_reason ||
            `本次前进 ${item.distance_feet} 尺，消耗 ${item.movement_cost_feet} 尺移动力。${item.reaches_this_step ? '到达后可触及。' : '之后还需继续靠近。'}`}</small></div>
          {!item.within_touch && <button type="button" className="btn-gold" aria-label={`靠近${item.name}`}
            disabled={blocked || view?.mode !== mode || Boolean(view?.disabled_reason || item.blocked_reason)}
            onClick={() => approach(item.target)}>{item.distance_feet === 0 && view?.stands_up ? '先起身（6 秒）' : '靠近（6 秒）'}</button>}
          {item.is_magically_asleep && <div className="approach-part">
            <small>{item.wake_disabled_reason || '接触唤醒需要一个动作。'}</small>
            <button type="button" className="btn-gold" aria-label={`唤醒${item.name}`}
              disabled={blocked || Boolean(item.wake_disabled_reason)}
              onClick={() => approach(item.target, 'wake')}>唤醒（6 秒）</button>
          </div>}
          {item.target.kind === 'ground' && <div className="approach-part">
            <small>{item.collect_disabled_reason || '拾取后会拿在手中。'}</small>
            <button type="button" className="btn-gold" aria-label={'拾取' + item.name}
              disabled={blocked || Boolean(item.collect_disabled_reason)}
              onClick={() => approach(item.target, 'collect_ground')}>拾取（6 秒）</button>
          </div>}
          {item.is_loose_part && <div className="approach-part">
            <small>{item.collect_disabled_reason || '可收进背包，带到破损处一起修复；每块部件只会合并一次。'}</small>
            <button type="button" className="btn-gold" aria-label={`拾取${item.name}`} disabled={blocked || Boolean(item.collect_disabled_reason)}
              onClick={() => approach(item.target, 'collect_part')}>拾取部件（6 秒）</button>
          </div>}
        </li>)}
      </ul>
      {!view?.targets?.length && <p>当前没有具备可靠位置的可接近目标。</p>}
      <div className="approach-actions">
        {view?.next_offset != null && <button type="button" disabled={blocked} onClick={() => refresh(view.next_offset)}>下一页目标</button>}
        <button type="button" className="btn-ghost" disabled={busy} onClick={() => refresh()}>刷新场景走位</button>
      </div>
    </div>
  </details>
}
