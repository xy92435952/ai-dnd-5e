import { useEffect, useRef, useState } from 'react'
import { feedbackApi } from '../api/client'
import '../styles/playtest-feedback.css'

const categories = {
  dm_ruling: 'AI 判罚存疑',
  rules_bug: '规则结算异常',
  ui_ux: '界面或操作卡手',
  pacing: '节奏与引导建议',
  praise: '精彩回合点赞',
}

export default function PlaytestFeedbackModal({ sessionId, revision, surface, activeActorId, target, onClose }) {
  const dialog = useRef(null)
  const [category, setCategory] = useState('dm_ruling')
  const [comment, setComment] = useState('')
  const [receipt, setReceipt] = useState(null)
  const [recent, setRecent] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const node = dialog.current
    if (node.showModal) node.showModal()
    else node.setAttribute('open', '')
    const controller = new AbortController()
    feedbackApi.mine(sessionId, controller.signal).then(rows => {
      if (!controller.signal.aborted) setRecent(rows)
    }).catch(() => {
      if (!controller.signal.aborted) setRecent(false)
    })
    return () => {
      controller.abort()
      node.close?.()
    }
  }, [sessionId])

  async function submit(event) {
    event.preventDefault()
    if (!comment.trim() || busy || receipt) return
    setBusy(true)
    setError('')
    try {
      setReceipt(await feedbackApi.submit({
        category, comment: comment.trim(), session_id: sessionId, target_log_id: target?.id,
        client_context: {
          surface, route: window.location.pathname, active_actor_id: activeActorId,
          viewport_width: window.innerWidth, viewport_height: window.innerHeight,
          renderer_mode: surface === 'combat' ? (document.querySelector('.diorama-battlefield') ? '2.5d' : '2d') : undefined,
        },
      }))
    } catch (err) {
      setError(err.message || '提交未完成，请稍后重试。')
    } finally {
      setBusy(false)
    }
  }

  const history = receipt ? [receipt, ...(recent || []).filter(row => row.id !== receipt.id)].slice(0, 20) : recent
  const version = receipt?.[surface === 'combat' ? 'combat_revision' : 'session_revision'] ?? revision
  return (
    <dialog ref={dialog} className="playtest-report" onKeyDown={event => event.stopPropagation()} aria-labelledby="report-title"
      onCancel={event => { event.preventDefault(); onClose() }}>
      <header><h2 id="report-title">⚑ 回合反馈</h2>
        <button type="button" aria-label="关闭反馈" onClick={onClose}>✕</button>
      </header>
      <p>自动附带当前回合快照{version != null && ' · 版本 #' + version}，仅收录你可见的日志。</p>
      {target?.content && <blockquote>{target.content.slice(0, 200)}</blockquote>}
      {receipt ? <section role="status">
        <strong>反馈已收录 · {receipt.captured_log_count} 条日志</strong>
        <p>回执编号 {receipt.id}</p>
        <button type="button" className="btn-fantasy" onClick={onClose}>返回桌台</button>
      </section> : <form onSubmit={submit}>
        <fieldset disabled={busy}>
          <legend>这一次，你想记录什么？</legend>
          {Object.entries(categories).map(([key, label]) => (
            <button key={key} type="button" aria-pressed={key === category} onClick={() => setCategory(key)}>{label}</button>
          ))}
          <label>反馈内容
            <textarea maxLength={2000} required rows={5} value={comment} onChange={event => setComment(event.target.value)}
              placeholder="写下发生了什么，以及你当时的期待…" />
          </label>
        </fieldset>
        {error && <p role="alert">{error}</p>}
        <footer><span>{comment.length} / 2000</span>
          <button type="submit" className="btn-fantasy" disabled={busy || !comment.trim()}>{busy ? '提交中…' : '提交反馈'}</button>
        </footer>
      </form>}
      <details>
        <summary>我在本局的最近反馈</summary>
        {history?.length ? history.map(row => <article key={row.id}>
          <strong>{categories[row.category]}</strong> · {new Date(row.created_at).toLocaleString()}
          <p>{row.comment}</p><small>#{row.id}</small>
        </article>) : <p>{history === null ? '读取中…' : history === false ? '暂时无法读取反馈' : '本局尚无反馈'}</p>}
      </details>
    </dialog>
  )
}
