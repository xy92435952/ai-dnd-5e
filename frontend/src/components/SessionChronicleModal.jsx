import { useEffect, useId, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { CHRONICLE_STATS, exportChroniclePng, highlightLabel } from '../utils/chroniclePosterCanvas'
import EntityMedallion from './EntityMedallion'
import '../styles/session-chronicle.css'

export default function SessionChronicleModal({ sessionId, onClose }) {
  const dialog = useRef(null)
  const titleId = useId()
  const [chronicle, setChronicle] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const element = dialog.current
    if (typeof element.showModal === 'function') {
      element.showModal()
      return () => element.close()
    }
    element.setAttribute('open', '')
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    gameApi.getChronicle(sessionId, controller.signal).then(data => {
      if (!controller.signal.aborted) setChronicle(data)
    }).catch(err => {
      if (!controller.signal.aborted) setError(err.message || '画报暂时无法读取。')
    })
    return () => controller.abort()
  }, [sessionId, attempt])

  async function commemorate() {
    if (busy) return
    setError('')
    setBusy('save')
    try {
      setChronicle(await gameApi.commemorateChronicle(sessionId))
    } catch (err) {
      setError(err.message || '人物志铭刻失败。')
    } finally {
      setBusy('')
    }
  }

  async function exportPoster() {
    if (busy) return
    setError('')
    setBusy('png')
    try {
      await exportChroniclePng(chronicle)
    } catch (err) {
      setError(err.message || '画报导出失败。')
    } finally {
      setBusy('')
    }
  }

  const hasEligible = chronicle?.party_honors.some(honor => honor.can_commemorate && !honor.already_commemorated)
  const showEngravedStatus = !hasEligible && chronicle?.party_honors.some(honor => honor.already_commemorated)
  return (
    <dialog ref={dialog} className="session-chronicle" aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); onClose() }}>
      <header className="chronicle-cover">
        <div>
          <p>✦ 冒险编年史</p>
          <h2 id={titleId}>{chronicle?.header.module_name || '冒险编年史画报'}</h2>
          {chronicle && <p>{chronicle.header.campaign_status} · {chronicle.header.elapsed_minutes} 分钟 · {chronicle.header.total_logs} 条纪事</p>}
        </div>
        <button className="btn-ghost chronicle-close" type="button" onClick={onClose} aria-label="关闭编年史">×</button>
      </header>
      {error && <p className="chronicle-error" role="alert">{error}</p>}
      {!chronicle && (error
        ? <button className="btn-secondary" type="button" onClick={() => {
          setError('')
          setAttempt(previous => previous + 1)
        }}>重新读取画报</button>
        : <p role="status">正在整理冒险纪事…</p>)}
      {chronicle && (
        <>
          <dl className="chronicle-stats" aria-label="战局统计">
            {[...CHRONICLE_STATS.map(([key, label]) => [label, chronicle.stats[key]]),
              ['战斗胜利', chronicle.header.combat_victories]].map(([label, value]) => (
              <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
            ))}
          </dl>
          <div className="chronicle-spread">
            <section aria-label="高光时刻">
              <h3>高光时刻</h3>
              {chronicle.highlights.length ? (
                <ol className="chronicle-highlights">
                  {chronicle.highlights.map(entry => <li key={entry.id}>
                    <strong>{highlightLabel(entry)}</strong>
                    <p>{entry.text}</p>
                  </li>)}
                </ol>
              ) : <p>暂无可展示的高光时刻。</p>}
            </section>
            <section aria-label="队伍荣誉">
              <h3>队伍荣誉</h3>
              <ul className="chronicle-honors">
                {chronicle.party_honors.map(honor => <li key={honor.character_id}>
                  <EntityMedallion entity={honor} size="sm" lifeState={honor.life_state} />
                  <div>
                    <strong>{honor.name}</strong>
                    <small>{honor.race} · {honor.char_class} · Lv {honor.level}</small>
                    <b>{honor.suggested_title}</b>
                    <p>{honor.suggested_scar}{honor.already_commemorated && <small> · 已铭刻</small>}</p>
                  </div>
                </li>)}
              </ul>
            </section>
          </div>
          <footer className="chronicle-actions">
            <button className="btn-gold" type="button" disabled={!hasEligible || Boolean(busy)} onClick={commemorate}>
              {busy === 'save' ? '铭刻中…' : showEngravedStatus ? '✓ 已铭刻至人物志' : '铭刻头衔与伤疤至人物志'}
            </button>
            <button className="btn-ghost" type="button" disabled={Boolean(busy)} onClick={exportPoster}>
              {busy === 'png' ? '正在绘制…' : '导出暗金画报 PNG'}
            </button>
          </footer>
        </>
      )}
    </dialog>
  )
}
