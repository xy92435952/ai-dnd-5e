import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useWebSocket } from '../useWebSocket'

const sockets = []

class MockWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 3

  constructor(url) {
    this.url = url
    this.readyState = MockWebSocket.CONNECTING
    this.send = vi.fn()
    this.close = vi.fn(() => {
      this.readyState = MockWebSocket.CLOSED
    })
    sockets.push(this)
  }
}

describe('useWebSocket reconnect behavior', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', MockWebSocket)
    localStorage.setItem('token', 'test token')
    sockets.length = 0
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    localStorage.clear()
    sockets.length = 0
  })

  it('abandons a handshake that never opens or closes', () => {
    renderHook(() => useWebSocket('session-1', vi.fn()))
    const old = sockets[0]
    act(() => vi.advanceTimersByTime(15000))
    expect(old.close).toHaveBeenCalled()
    act(() => vi.advanceTimersByTime(1000))
    expect(sockets).toHaveLength(2)
  })

  it('detects a silent half-open connection and ignores its late close', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))
    const old = sockets[0]
    act(() => { old.readyState = MockWebSocket.OPEN; old.onopen() })
    act(() => vi.advanceTimersByTime(45000))
    expect(result.current.connected).toBe(false)
    expect(old.send).toHaveBeenCalledWith(JSON.stringify({ type: 'ping' }))
    act(() => vi.advanceTimersByTime(1000))
    act(() => old.onclose({ code: 1006 }))
    expect(sockets).toHaveLength(2)
  })

  it('keeps a responsive connection and resumes immediately when network returns', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))
    const old = sockets[0]
    act(() => { old.readyState = MockWebSocket.OPEN; old.onopen() })
    for (let i = 0; i < 8; i++) {
      act(() => {
        vi.advanceTimersByTime(15000)
        old.onmessage({ data: JSON.stringify({ type: 'pong' }) })
      })
    }
    expect(result.current.connected).toBe(true)
    act(() => old.onclose({ code: 1006 }))
    act(() => window.dispatchEvent(new Event('online')))
    expect(sockets).toHaveLength(2)
  })

  it('does not steal a replacement page connection when online returns', () => {
    renderHook(() => useWebSocket('session-1', vi.fn()))
    act(() => sockets[0].onclose({ code: 4000 }))
    act(() => window.dispatchEvent(new Event('online')))
    expect(sockets).toHaveLength(1)
  })

  it('reconnects after non-auth disconnects', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))

    expect(result.current.connected).toBe(false)
    expect(result.current.send).toEqual(expect.any(Function))
    expect(sockets).toHaveLength(1)
    expect(sockets[0].url).toContain('/api/ws/sessions/session-1?token=test%20token')

    act(() => {
      sockets[0].onclose({ code: 1006 })
    })
    expect(result.current.status).toMatchObject({
      state: 'reconnecting',
      label: '正在重连',
      closeCode: 1006,
      retryInMs: 1000,
    })
    expect(sockets).toHaveLength(1)

    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(sockets).toHaveLength(2)
  })

  it('exposes connected status after opening and resets retry count', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))

    act(() => {
      sockets[0].onopen()
    })

    expect(result.current.connected).toBe(true)
    expect(result.current.status).toMatchObject({
      state: 'connected',
      label: '同步在线',
      retryInMs: null,
    })
  })

  it('does not reconnect after auth closes and explains login recovery', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))

    act(() => {
      sockets[0].onclose({ code: 4401 })
      vi.advanceTimersByTime(30000)
    })

    expect(sockets).toHaveLength(1)
    expect(result.current.status).toMatchObject({
      state: 'auth_error',
      label: '登录失效',
      canRetry: false,
      closeCode: 4401,
    })
  })

  it('does not reconnect after permission closes and explains room access', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))

    act(() => {
      sockets[0].onclose({ code: 4403 })
      vi.advanceTimersByTime(30000)
    })

    expect(sockets).toHaveLength(1)
    expect(result.current.status).toMatchObject({
      state: 'permission_error',
      label: '无房间权限',
      canRetry: false,
      closeCode: 4403,
    })
  })

  it('yields to a newer page without reclaiming its connection or sending heartbeats', () => {
    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))
    const socket = sockets[0]
    act(() => {
      socket.readyState = MockWebSocket.OPEN
      socket.onopen()
    })
    act(() => {
      socket.readyState = MockWebSocket.CLOSED
      socket.onclose({ code: 4000 })
      vi.advanceTimersByTime(60000)
    })

    expect(sockets).toHaveLength(1)
    expect(socket.send).not.toHaveBeenCalled()
    expect(result.current.connected).toBe(false)
    expect(result.current.send({ type: 'pong' })).toBe(false)
    expect(result.current.status).toMatchObject({
      state: 'replaced', label: '已在其他页面连接',
      canRetry: false, retryInMs: null, closeCode: 4000,
    })
  })

  it('exposes missing-token status instead of opening a socket', () => {
    localStorage.clear()

    const { result } = renderHook(() => useWebSocket('session-1', vi.fn()))

    expect(sockets).toHaveLength(0)
    expect(result.current.connected).toBe(false)
    expect(result.current.status).toMatchObject({
      state: 'missing_token',
      label: '需要登录',
      canRetry: false,
    })
  })


  it('retires the previous credential before a cross-tab replacement notification reaches React', () => {
    const onEvent = vi.fn()
    const { result } = renderHook(() => useWebSocket('session-1', onEvent))
    const old = sockets[0]
    act(() => {
      old.readyState = MockWebSocket.OPEN
      old.onopen()
    })
    const oldSend = result.current.send
    let sentWithOldCredential
    act(() => {
      localStorage.setItem('token', 'replacement fixture')
      old.onmessage({ data: JSON.stringify({ type: 'old_private_prompt' }) })
      sentWithOldCredential = oldSend({ type: 'old_action' })
      window.dispatchEvent(new StorageEvent('storage', { key: 'token' }))
    })

    expect(onEvent).not.toHaveBeenCalled()
    expect(sentWithOldCredential).toBe(false)
    expect(old.send).not.toHaveBeenCalled()
    expect(old.close).toHaveBeenCalledOnce()
    expect(sockets).toHaveLength(2)
    const current = sockets[1]
    expect(current.url).toContain('/session-1?token=replacement%20fixture')

    const newMessage = { type: 'new_private_prompt' }
    act(() => {
      current.readyState = MockWebSocket.OPEN
      current.onopen()
      old.onmessage({ data: JSON.stringify({ type: 'late_old_prompt' }) })
      old.onclose({ code: 4401 })
      current.onmessage({ data: JSON.stringify(newMessage) })
    })
    expect(onEvent).toHaveBeenCalledExactlyOnceWith(newMessage)
    expect(result.current.connected).toBe(true)
    expect(oldSend({ type: 'old_action' })).toBe(false)
    expect(result.current.send({ type: 'new_action' })).toBe(true)
    expect(current.send).toHaveBeenCalledExactlyOnceWith(JSON.stringify({ type: 'new_action' }))
  })

  it('discards old messages and heartbeats when another tab logs out', () => {
    const onEvent = vi.fn()
    const { result } = renderHook(() => useWebSocket('session-1', onEvent))
    const old = sockets[0]
    act(() => {
      old.readyState = MockWebSocket.OPEN
      old.onopen()
      localStorage.removeItem('token')
      old.onmessage({ data: JSON.stringify({ type: 'old_private_prompt' }) })
      vi.advanceTimersByTime(15000)
      window.dispatchEvent(new StorageEvent('storage', { key: 'token' }))
    })
    act(() => {
      old.onclose({ code: 1006 })
      window.dispatchEvent(new Event('online'))
      vi.advanceTimersByTime(60000)
    })

    expect(onEvent).not.toHaveBeenCalled()
    expect(old.send).not.toHaveBeenCalled()
    expect(old.close).toHaveBeenCalledOnce()
    expect(sockets).toHaveLength(1)
    expect(result.current.connected).toBe(false)
    expect(result.current.status.state).toBe('missing_token')
    expect(result.current.send({ type: 'old_action' })).toBe(false)
  })

  it('prevents a former credential retry from starting a replacement connection', () => {
    renderHook(() => useWebSocket('session-1', vi.fn()))
    const old = sockets[0]
    act(() => old.onclose({ code: 1006 }))
    act(() => {
      localStorage.setItem('token', 'replacement fixture')
      vi.advanceTimersByTime(1000)
    })
    expect(sockets).toHaveLength(1)
    act(() => window.dispatchEvent(new StorageEvent('storage', { key: 'token' })))
    expect(sockets).toHaveLength(2)
    expect(sockets[1].url).toContain('/session-1?token=replacement%20fixture')
    act(() => vi.advanceTimersByTime(1000))
    expect(sockets).toHaveLength(2)
  })

  it('ignores late events from the StrictMode socket and keeps one live heartbeat', () => {
    const onEvent = vi.fn()
    const { result, unmount } = renderHook(() => useWebSocket('session-1', onEvent), { reactStrictMode: true })
    expect(sockets).toHaveLength(2)
    const [old, current] = sockets
    act(() => {
      current.readyState = MockWebSocket.OPEN
      current.onopen()
      old.onclose({ code: 1006 })
      old.onopen()
      old.onerror(new Error('late connection error'))
      old.onmessage({ data: JSON.stringify({ type: 'room_dissolved' }) })
      vi.advanceTimersByTime(30000)
    })
    expect(result.current.status.state).toBe('connected')
    expect(sockets).toHaveLength(2)
    expect(current.send).toHaveBeenCalledTimes(2)
    expect(old.send).not.toHaveBeenCalled()
    expect(onEvent).not.toHaveBeenCalled()
    unmount()
    act(() => {
      current.onclose({ code: 1006 })
      vi.advanceTimersByTime(30000)
    })
    expect(sockets).toHaveLength(2)
  })

  it('does not dispatch or reconnect the previous room after switching sessions', () => {
    const onEvent = vi.fn()
    const { result, rerender } = renderHook(({ id }) => useWebSocket(id, onEvent), { initialProps: { id: 'old-room' } })
    const old = sockets[0]
    rerender({ id: 'new-room' })
    const current = sockets[1]
    act(() => {
      current.onopen()
      old.onmessage({ data: JSON.stringify({ type: 'game_started' }) })
      old.onclose({ code: 4403 })
      vi.advanceTimersByTime(30000)
    })
    expect(result.current.connected).toBe(true)
    expect(onEvent).not.toHaveBeenCalled()
    expect(sockets).toHaveLength(2)
    expect(current.url).toContain('/new-room?')
  })
})
