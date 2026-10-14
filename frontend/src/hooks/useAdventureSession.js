/**
 * useAdventureSession — Adventure 页面会话加载 + 三个主状态的容器。
 *
 * 管的事情：
 *   - session / player / companions 三个 state
 *   - loadSession()：从后端拉 /game/sessions/{id}，写回上述 state
 *   - 战斗激活时自动导航到 /combat/{id}
 *   - mount 时自动加载一次
 *
 * 不管的事情（让 Adventure 通过 onLoaded callback 处理）：
 *   - logs 同步（Adventure 的 addLog 在太多地方被调用，logs state 留给 Adventure 管）
 *   - last_turn 恢复（要调 useSkillCheck / useState 的 setter）
 *   - 首次剧场模式（要调 useDialogueFlow.enterStage）
 *   - WS 重连补漏（依赖外部的 wsConnected / room 状态）
 *
 * @param {{
 *   sessionId: string,
 *   onLoaded?: (data: import('../types/api-responses').SessionDetail) => void,
 *   onError?:  (err: Error) => void,
 * }} deps
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { gameApi } from '../api/client'
import { useGameStore } from '../store/gameStore'

export function useAdventureSession({ sessionId, onLoaded, onError, revisionSync }) {
  const navigate = useNavigate()
  const setCombatActive = useGameStore(s => s.setCombatActive)
  const beginSnapshot = revisionSync?.beginSnapshot
  const cancelSnapshot = revisionSync?.cancelSnapshot
  const acceptSnapshot = revisionSync?.acceptSnapshot

  const [session,    setSession]    = useState(null)
  const [player,     setPlayer]     = useState(null)
  const [companions, setCompanions] = useState([])

  // 用 ref 转发 callback，保持 loadSession 引用稳定（不会因 callback 重建而触发 useEffect）
  // 同时调用时拿到的总是最新 callback（闭包陈旧问题不会发生）
  const onLoadedRef = useRef(onLoaded)
  const onErrorRef  = useRef(onError)
  const lifecycleRef = useRef(0)
  const retryTimerRef = useRef(null)
  const retryCountRef = useRef(0)
  const loadRef = useRef(null)
  useEffect(() => { onLoadedRef.current = onLoaded })
  useEffect(() => { onErrorRef.current  = onError })
  useEffect(() => () => {
    lifecycleRef.current += 1
    clearTimeout(retryTimerRef.current)
    retryCountRef.current = 0
  }, [sessionId])

  const loadSession = useCallback(async ({ throwOnError = false, snapshot: providedSnapshot } = {}) => {
    const lifecycle = lifecycleRef.current
    const requestToken = beginSnapshot?.('session')
    try {
      const data = providedSnapshot || await gameApi.getSession(sessionId)
      if (providedSnapshot && data.session_id && data.session_id !== sessionId) throw new Error('恢复结果属于另一份存档')
      if (lifecycle !== lifecycleRef.current) {
        cancelSnapshot?.(requestToken)
        return null
      }
      const accepted = acceptSnapshot?.({
        domain: 'session',
        resource: 'session',
        revision: data.session_revision,
        requestToken,
      }) ?? { accepted: true }
      if (!accepted.accepted) return null

      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
      retryCountRef.current = 0
      setSession(data)
      setPlayer(data.player)
      setCompanions(data.companions || [])
      setCombatActive(false)
      if (data.combat_active) {
        navigate(`/combat/${sessionId}`)
        return data
      }
      // logs 和其他下游副作用交给 Adventure 的 onLoaded 处理
      onLoadedRef.current?.(data)
      return data
    } catch (e) {
      cancelSnapshot?.(requestToken)
      if (lifecycle !== lifecycleRef.current) return null
      const status = e?.status ?? e?.response?.status
      if (!status || status >= 500 || status === 408 || status === 429) {
        clearTimeout(retryTimerRef.current)
        const delay = Math.min(3000 * 2 ** retryCountRef.current++, 30000)
        retryTimerRef.current = setTimeout(() => loadRef.current?.(), delay)
      }
      onErrorRef.current?.(e)
      if (throwOnError) throw e
      return null
    }
  }, [acceptSnapshot, beginSnapshot, cancelSnapshot, sessionId, navigate, setCombatActive])

  useEffect(() => { loadRef.current = loadSession }, [loadSession])
  useEffect(() => {
    const resume = () => {
      if (!retryTimerRef.current) return
      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
      void loadRef.current?.()
    }
    window.addEventListener('online', resume)
    return () => window.removeEventListener('online', resume)
  }, [])

  // mount 时自动加载一次
  useEffect(() => {
    loadSession()
  }, [sessionId, loadSession])

  return {
    session, setSession,
    player, setPlayer,
    companions, setCompanions,
    loadSession,
  }
}
