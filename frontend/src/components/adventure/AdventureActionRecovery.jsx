import { useEffect, useRef, useState } from 'react'
import { gameApi } from '../../api/client'

export default function AdventureActionRecovery({ sessionId, pending, disabled, onRecovered, onError }) {
  const [busy, setBusy] = useState(false)
  const [unknownCommand, setUnknownCommand] = useState(null)
  const [receiptStatus, setReceiptStatus] = useState(null)
  const [checking, setChecking] = useState(false)
  const [notice, setNotice] = useState('')
  const callbacks = useRef({ onRecovered, onError })
  const busyRef = useRef(false)
  const active = useRef(true)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])
  useEffect(() => { callbacks.current = { onRecovered, onError } }, [onRecovered, onError])
  useEffect(() => {
    if (!pending || disabled || !gameApi.inspectActionResult) return
    let cancelled = false
    let timer
    let failures = 0
    const check = async () => {
      if (busyRef.current) { timer = setTimeout(check, 5000); return }
      busyRef.current = true; setChecking(true)
      let done = false
      try {
        const result = await gameApi.inspectActionResult(sessionId)
        // Confirmation clears pending storage. Its notification can clean up
        // this effect before the fresh narration has been applied to the page.
        if (result.status === 'completed') {
          done = true
          if (active.current) await callbacks.current.onRecovered(result)
        } else if (!cancelled) {
          setReceiptStatus(result.status); setNotice(''); failures = 0
          if (result.status === 'unknown') {
            await callbacks.current.onRecovered(result)
            if (!cancelled) setUnknownCommand(pending)
            done = true
          }
        }
      } catch {
        if (!cancelled) { setNotice('暂时无法核对结果，原行动已保留；正在重新连接。'); failures++ }
      } finally {
        busyRef.current = false
        if (active.current) setChecking(false)
        if (!cancelled && !done) timer = setTimeout(check, Math.min(5000 * Math.max(1, failures), 30000))
      }
    }
    timer = setTimeout(check, 3000)
    return () => { cancelled = true; clearTimeout(timer) }
  }, [sessionId, pending, disabled])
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
      : receiptStatus === 'pending'
        ? '服务器仍在处理原行动，正在自动核对，请勿重复发送。'
        : receiptStatus === 'not_found'
          ? '服务器尚未记录原行动。可以沿用原请求编号重试。'
          : '原行动已保留，正在自动核对结果；已完成的回复会自动恢复。'}</span>
    <span>{command.resolution_id ? '继续叙述已结算的检定' : command.action_text}</span>
    {notice && <span>{notice}</span>}
    <button className="btn-fantasy" disabled={disabled || busy || checking} onClick={() => run(false)}>
      {busy ? '确认中…' : checking ? '正在读取回执…' : receiptStatus === 'not_found' ? '重试原行动' : '确认上次行动结果'}
    </button>
    {unknown && <button className="btn-ghost" disabled={disabled || busy || checking} onClick={() => run(true)}>
      已核对存档，结束本次确认
    </button>}
  </div>
}
