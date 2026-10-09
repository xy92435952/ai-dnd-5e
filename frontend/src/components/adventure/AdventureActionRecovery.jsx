import { useEffect, useRef, useState } from 'react'
import { gameApi } from '../../api/client'

export default function AdventureActionRecovery({ sessionId, pending, disabled, onRecovered, onError }) {
  const [busy, setBusy] = useState(false)
  const [unknownCommand, setUnknownCommand] = useState(null)
  const busyRef = useRef(false)
  const active = useRef(true)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])
  if (!pending) return null
  const unknown = unknownCommand === pending
  const command = JSON.parse(pending)
  const run = async acknowledge => {
    if (busyRef.current || disabled) return
    busyRef.current = true
    setBusy(true)
    try {
      const result = acknowledge
        ? await gameApi.acknowledgeUnknownAction(sessionId)
        : await gameApi.recoverAction(sessionId)
      if (active.current) {
        setUnknownCommand(result?.status === 'unknown' ? pending : null)
        await onRecovered(result)
      }
    } catch (error) { if (active.current) onError(error.message) }
    finally { busyRef.current = false; if (active.current) setBusy(false) }
  }
  return <div className="rest-selection-status" role="status" aria-label="行动结果确认">
    <span>{unknown
      ? '无法确认上次请求的结果。已刷新存档，请核对剧情和资源；不要重复执行原行动。'
      : '有一项行动等待确认。将先查询结果；若尚未提交，再重试原行动。'}</span>
    <span>{command.resolution_id ? '继续叙述已结算的检定' : command.action_text}</span>
    <button className="btn-fantasy" disabled={disabled || busy} onClick={() => run(false)}>
      {busy ? '确认中…' : '确认上次行动结果'}
    </button>
    {unknown && <button className="btn-ghost" disabled={disabled || busy} onClick={() => run(true)}>
      已核对存档，结束本次确认
    </button>}
  </div>
}
