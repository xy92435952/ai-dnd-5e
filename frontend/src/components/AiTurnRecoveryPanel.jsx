import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { gameApi } from '../api/client'
import { aiTurnCommands, subscribeAiTurn } from '../api/aiTurnCommands'
import './AiTurnRecoveryPanel.css'

export default function AiTurnRecoveryPanel({ sessionId, userId, disabled = false, refresh, onRecovered }) {
  const pending = useSyncExternalStore(subscribeAiTurn, () => aiTurnCommands.pending(sessionId, userId))
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState(''), [error, setError] = useState('')
  const alive = useRef(true), inFlight = useRef(false)
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [sessionId, userId])
  async function recover() {
    if (disabled || inFlight.current) return
    inFlight.current = true; setBusy(true); setError('')
    try {
      const answer = await aiTurnCommands.recover(sessionId, userId,
        body => gameApi.aiTurn(sessionId, body.expected_turn_token, body.combat_id), refresh)
      if (!alive.current || !answer) return
      setNotice([answer.notice, answer.result?.narration].filter(Boolean).join(' '))
      onRecovered?.(answer)
    } catch (problem) {
      if (alive.current) setError(problem.status === 403 ? '当前权限无法确认该行动，请同步房间后再试。' :
        '暂时无法确认AI行动。原请求已保留，恢复连接后再试。')
    } finally {
      inFlight.current = false
      if (alive.current) setBusy(false)
    }
  }
  if (!pending && !notice && !error) return null
  return <section className="ai-turn-recovery panel" aria-label="AI行动恢复">
    <strong>{pending ? '上次AI行动尚未确认' : 'AI行动已确认'}</strong>
    {pending && <>
      <p>连接可能在回应到达前中断。确认原回合后再继续；已完成的结束回合不会重复结算。</p>
      <button type="button" className="btn-gold" disabled={disabled || busy} onClick={recover}>
        {busy ? '正在确认…' : '确认上次AI行动'}
      </button>
    </>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </section>
}
