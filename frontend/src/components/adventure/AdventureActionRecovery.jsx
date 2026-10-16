import { useEffect, useRef, useState } from 'react'
import { gameApi } from '../../api/client'

export default function AdventureActionRecovery({ sessionId, pending, retryable = false, disabled, onRecovered, onError }) {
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
    // A confirmed generation failure waits for the player, without background
    // polling or model calls. Uncertain delivery retains read-only recovery.
    if (!pending || retryable || disabled || !gameApi.inspectActionResult) return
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
  }, [sessionId, pending, retryable, disabled])
  if (!pending) return null
  const unknown = unknownCommand === pending
  const command = JSON.parse(pending)
  const run = async acknowledge => {
    if (busyRef.current || disabled) return
    busyRef.current = true
    setBusy(true)
    setReceiptStatus(null)
    setNotice('')
    try {
      const result = acknowledge
        ? await gameApi.acknowledgeUnknownAction(sessionId)
        : await gameApi.recoverAction(sessionId)
      if (active.current) {
        setReceiptStatus(result?.status)
        setUnknownCommand(result?.status === 'unknown' ? pending : null)
        await onRecovered(result)
      }
    } catch (error) { if (active.current) onError(error.message) }
    finally { busyRef.current = false; if (active.current) setBusy(false) }
  }
  const title = busy ? '正在恢复 DM 的回应…' : retryable ? 'DM 的回应暂时中断了' : '正在找回这次行动'
  const description = busy
    ? '请稍候，完成后会自动显示结果。你的行动已保留，无需再次发送。'
    : retryable
      ? '你的行动已保留，这次没有推进剧情。点击下方按钮即可重试，无需重新输入。'
      : unknown
        ? '无法确认上次请求的结果。已刷新存档，请核对剧情和资源；不要重复执行原行动。'
        : receiptStatus === 'pending'
          ? '服务器仍在处理原行动，正在自动核对，请勿重复发送。'
          : receiptStatus === 'not_found'
            ? '暂未找到这次行动的回复。点击重试即可继续，系统会避免重复执行。'
            : '原行动已保留，正在自动核对结果；已完成的回复会自动恢复。'
  return <section className="action-recovery-card" aria-label="行动结果确认" aria-busy={busy || checking}>
    <div className="action-recovery-copy" role="status">
      <strong>{title}</strong>
      <p>{description}</p>
      <blockquote>{command.resolution_id ? '继续叙述已结算的检定' : command.action_text}</blockquote>
      {command.resolution_id && <p>骰点和检定结果已保存，只会续写后续剧情，无需重新掷骰。</p>}
      {!busy && notice && !retryable && <p>{notice}</p>}
      {retryable && !busy && <small>暂时不方便继续的话，可以稍后回到本页重试；同一标签页刷新也会保留。</small>}
    </div>
    <div className="action-recovery-buttons">
      <button className="btn-fantasy" disabled={disabled || busy || checking} onClick={() => run(false)}>
        {busy ? '正在恢复回应…' : checking ? '正在核对结果…' : retryable
          ? command.resolution_id ? '继续生成检定结果' : '重试这次行动'
          : receiptStatus === 'not_found' ? '重试这次行动' : '确认上次行动结果'}
      </button>
      {unknown && !retryable && <button className="btn-ghost" disabled={disabled || busy || checking} onClick={() => run(true)}>
        已核对存档，结束本次确认
      </button>}
    </div>
  </section>
}
