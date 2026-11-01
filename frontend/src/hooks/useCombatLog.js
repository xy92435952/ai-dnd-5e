import { useCallback, useEffect, useRef, useState } from 'react'

export function useCombatLog(initialLogs = []) {
  const [logs, setLogs] = useState(initialLogs)
  const logsEndRef = useRef(null)

  useEffect(() => {
    // Keep new entries visible without moving the battlefield or page focus.
    const container = logsEndRef.current?.parentElement
    if (container) container.scrollTop = container.scrollHeight
  }, [logs])

  const addLog = useCallback((entry) => {
    setLogs(prev => {
      const savedId = entry.id || entry.log_id
      if (savedId && prev.some(log => (log.id || log.log_id) === savedId)) return prev
      return [...prev, { ...entry, id: savedId || `log-${Date.now()}-${Math.random()}`,
        ...(savedId ? { _awaitingSnapshot: true } : {}) }]
    })
  }, [])

  return {
    logs,
    setLogs,
    addLog,
    logsEndRef,
  }
}
