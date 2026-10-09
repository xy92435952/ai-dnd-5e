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
    setLogs(prev => [...prev, { id: `log-${Date.now()}-${Math.random()}`, ...entry }])
  }, [])

  return {
    logs,
    setLogs,
    addLog,
    logsEndRef,
  }
}
