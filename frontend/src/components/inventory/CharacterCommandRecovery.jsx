import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { charactersApi } from '../../api/client'

const subscribe = callback => {
  window.addEventListener('character-command-change', callback)
  return () => window.removeEventListener('character-command-change', callback)
}

export default function CharacterCommandRecovery({ characterId, onRecovered, onError }) {
  const busyRef = useRef(false)
  const [busy, setBusy] = useState(false)
  const generation = useRef(0)
  useEffect(() => {
    generation.current += 1
    busyRef.current = false
    setBusy(false)
    return () => { generation.current += 1 }
  }, [characterId])
  const pending = useSyncExternalStore(subscribe, () => charactersApi.pendingCommand?.(characterId) || null)
  if (!pending) return null
  let upgrade = false
  try { upgrade = JSON.parse(pending).path === 'level-up' } catch { /* Recovery reports unreadable saved commands. */ }
  return <div role="status" className="inventory-message">
    {upgrade ? '有一次升级尚未确认，确认后再进行下一次升级。' : '有一项角色操作等待确认。'}
    <button type="button" className="btn-ghost" disabled={busy} onClick={async () => {
      if (busyRef.current) return
      busyRef.current = true
      const activeGeneration = generation.current
      setBusy(true)
      try {
        const result = await charactersApi.recoverCommand(characterId)
        if (activeGeneration === generation.current) await onRecovered?.(result)
      }
      catch (error) { if (activeGeneration === generation.current) onError?.(error.message) }
      finally {
        if (activeGeneration === generation.current) { busyRef.current = false; setBusy(false) }
      }
    }}>{busy ? '确认中…' : upgrade ? '确认升级结果' : '确认角色操作结果'}</button>
  </div>
}
