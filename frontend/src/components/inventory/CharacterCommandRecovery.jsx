import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { charactersApi } from '../../api/client'

const subscribe = callback => {
  window.addEventListener('character-command-change', callback)
  return () => window.removeEventListener('character-command-change', callback)
}

export default function CharacterCommandRecovery({ characterId, onRecovered, onError }) {
  const busyRef = useRef(false)
  const [busy, setBusy] = useState(false)
  const [syncError, setSyncError] = useState('')
  const generation = useRef(0)
  useEffect(() => {
    generation.current += 1
    busyRef.current = false
    setBusy(false)
    setSyncError('')
    let active = true
    if (characterId) charactersApi.restorePendingCommand?.(characterId)?.catch(() => {
      if (active) setSyncError('未能读取未完成的角色操作，请重新确认。')
    })
    return () => { active = false; generation.current += 1 }
  }, [characterId])
  const pending = useSyncExternalStore(subscribe, () => charactersApi.pendingCommand?.(characterId) || null)
  if (!pending && !syncError) return null
  let upgrade = false
  let activity = null
  try { const saved = JSON.parse(pending); upgrade = saved.path === 'level-up'; activity = saved.activity } catch { /* Recovery reports unreadable saved commands. */ }
  const execute = async cancel => {
    if (busyRef.current) return
    busyRef.current = true
    const activeGeneration = generation.current
    setBusy(true)
    setSyncError('')
    try {
      const result = await (cancel ? charactersApi.cancelActivity(characterId) : charactersApi.recoverCommand(characterId))
      if (activeGeneration === generation.current) await onRecovered?.(result)
    } catch (error) { if (activeGeneration === generation.current) { setSyncError(error.message); onError?.(error.message) } }
    finally {
      if (activeGeneration === generation.current) { busyRef.current = false; setBusy(false) }
    }
  }
  return <div role="status" className="inventory-message character-command-recovery">
    <span>{syncError || (activity ? `活动进度已保存，还需 ${activity.remaining_seconds} 秒游戏时间。请先结算同伴的施法，再继续活动。`
      : upgrade ? '有一次升级尚未确认，确认后再进行下一次升级。' : '有一项角色操作等待确认。')}</span>
    <div className="character-command-recovery-actions">
    <button type="button" className="btn-ghost" disabled={busy} onClick={() => execute(false)}>
      {busy ? '确认中…' : activity ? '继续活动' : upgrade ? '确认升级结果' : '确认角色操作结果'}</button>
    {activity && <button type="button" className="btn-ghost" disabled={busy} onClick={() => execute(true)}>停止活动</button>}
    </div>
  </div>
}
