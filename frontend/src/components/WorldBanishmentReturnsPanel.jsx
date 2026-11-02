import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { gameApi } from '../api/client'
import WorldBanishmentSiteReview from './WorldBanishmentSiteReview'
import './WorldBanishmentReturnsPanel.css'

const subscribe = callback => {
  window.addEventListener('world-banishment-return-change', callback)
  return () => window.removeEventListener('world-banishment-return-change', callback)
}
const labels = { active: '放逐中', waiting: '等待返场', resolving: '等待选择' }
const subscribeSite = callback => {
  window.addEventListener('world-banishment-site-change', callback)
  return () => window.removeEventListener('world-banishment-site-change', callback)
}

export default function WorldBanishmentReturnsPanel({ sessionId, characterId, userId, revision, disabled = false, onChanged }) {
  const [view, setView] = useState(null), [error, setError] = useState('')
  const [result, setResult] = useState(null), [busy, setBusy] = useState(false)
  const [confirmEnd, setConfirmEnd] = useState(null)
  const [site, setSite] = useState(null)
  const alive = useRef(true), sequence = useRef(0), inFlight = useRef(false), changed = useRef(onChanged)
  changed.current = onChanged
  const pending = useSyncExternalStore(subscribe, () => gameApi.pendingWorldReturn?.(sessionId, characterId, userId) || null)
  const pendingSite = useSyncExternalStore(subscribeSite, () => gameApi.pendingWorldReturnSite?.(sessionId, userId) || null)
  const accept = useCallback(fresh => setView(previous => previous && fresh &&
    Number(previous.session_revision) > Number(fresh.session_revision) ? previous : fresh), [])
  const refresh = useCallback(async () => {
    const token = ++sequence.current
    try {
      const fresh = await gameApi.worldReturnsView(sessionId, characterId)
      if (alive.current && token === sequence.current) { accept(fresh); setError('') }
    } catch (problem) {
      if (alive.current && token === sequence.current) {
        if ([403, 404].includes(problem.status)) setView(null)
        setError(problem.message)
      }
    }
  }, [sessionId, characterId, accept])
  useEffect(() => {
    alive.current = true
    if (sessionId && characterId && userId) refresh()
    return () => { alive.current = false; sequence.current += 1 }
  }, [sessionId, characterId, userId, revision, refresh])
  async function resolve(returnId, endConcentration = false) {
    if (inFlight.current || disabled) return
    inFlight.current = true
    setBusy(true); setError(''); sequence.current += 1
    try {
      const response = returnId
        ? await (endConcentration ? gameApi.endWorldBanishmentConcentration : gameApi.resolveWorldReturn)(sessionId, characterId, userId, returnId)
        : await gameApi.recoverWorldReturn(sessionId, characterId, userId)
      if (!alive.current) return
      accept(response.view); setResult(response.result || null); setConfirmEnd(null)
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
  // A later authoritative snapshot can finish the choice in another panel or tab.
  // Do not keep telling the player to answer a prompt which no longer exists.
  const visibleResult = ['awaiting_choice', 'reviewed', 'no_space'].includes(result?.status) && view &&
    Number(view.session_revision) > Number(result.session_revision) &&
    !view.entries?.some(item => item.id === result.return_id) ? null : result
  if (!characterId || !userId || (!view?.entries?.length && !view?.concentrations?.length && !pending && !pendingSite && !site && !error && !visibleResult)) return null
  const blocked = disabled || busy || Boolean(pending) || Boolean(pendingSite) || Boolean(site)
  return <section className="world-returns-panel panel" aria-label="放逐与返场">
    <h3>放逐与返场</h3>
    <p>这里保留仍在放逐或等待返回的角色。确认返场不会额外推进时间；落点危险和豁免会继续结算。</p>
    {error && <p role="alert">{error}</p>}
    {pending && <div className="world-returns-recovery" role="status">
      <p>上次返场或结束专注操作尚未确认。取回原结果不会重复伤害或消耗资源。</p>
      <button type="button" className="btn-gold" disabled={disabled || busy} onClick={() => resolve()}>取回返场结果</button>
    </div>}
    {visibleResult && <p role="status">{visibleResult.message}{visibleResult.damage != null ? ` 返场危险伤害：${visibleResult.damage}。` : ''}</p>}
    {Boolean(view?.concentrations?.length) && <ul aria-label="你的放逐专注">
      {view.concentrations.map(item => <li key={item.id}>
        <div><strong>{item.caster_name} · 维持放逐</strong>
          <span>可以主动结束，不消耗动作或推进时间；这次施法的所有目标都会尝试返场。</span>
          {item.disabled_reason && <small>{item.disabled_reason}</small>}
          {confirmEnd === item.id && <p>确定结束这次专注？返回者可能重新出现，落点危险仍需结算。</p>}
        </div>
        {confirmEnd === item.id ? <>
          <button type="button" className="btn-gold" disabled={blocked || !item.can_end}
            onClick={() => resolve(item.id, true)}>确认结束放逐专注</button>
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => setConfirmEnd(null)}>继续维持</button>
        </> : <button type="button" className="btn-ghost" disabled={blocked || !item.can_end}
          onClick={() => setConfirmEnd(item.id)}>结束放逐专注</button>}
      </li>)}
    </ul>}
    <ul aria-label="待返场者">
      {(view?.entries || []).map(item => <li key={item.id}>
        <div><strong>{item.name} · {labels[item.status] || '状态待确认'}</strong>
          <span>{item.description}</span>{item.disabled_reason && <small>{item.disabled_reason}</small>}</div>
        {item.status === 'waiting' && <button type="button" className="btn-gold" aria-label={`确认${item.name}返场`}
          disabled={blocked || !item.can_resolve} onClick={() => resolve(item.id)}>检查并确认返场</button>}
        {item.can_review_site && <button type="button" className="btn-ghost" aria-label={`复核${item.name}返场现场`}
          disabled={blocked} onClick={() => setSite(item.id)}>主持者复核现场</button>}
      </li>)}
    </ul>
    {(site || pendingSite) && <WorldBanishmentSiteReview key={site || 'recovery'} sessionId={sessionId} userId={userId}
      returnId={site} pending={pendingSite} disabled={disabled || busy || Boolean(pending)} onClose={() => setSite(null)}
      onCompleted={value => { setResult(value); setSite(null) }} onFailed={problem => setError(problem.message)}
      onChanged={async () => { await changed.current?.(); const fresh = await gameApi.worldReturnsView(sessionId, characterId); accept(fresh) }} />}
    <button type="button" className="btn-ghost" disabled={busy} onClick={() => refresh()}>刷新返场状态</button>
  </section>
}
