/**
 * useAdventureSession 单元测试 — 加载 session、战斗激活时跳转、onLoaded 回调。
 *
 * mock：gameApi.getSession / react-router 的 useNavigate / Zustand store。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, useEffect } from 'react'
import { MemoryRouter, useLocation } from 'react-router-dom'

vi.mock('../../api/client', () => ({
  gameApi: {
    getSession: vi.fn(),
  },
}))

import { gameApi } from '../../api/client'
import { useAdventureSession } from '../useAdventureSession'
import { useRevisionedSync } from '../useRevisionedSync'

let currentPath = '/'

function deferred() {
  let resolve
  let reject
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function LocationProbe() {
  const { pathname } = useLocation()
  useEffect(() => {
    currentPath = pathname
  }, [pathname])
  return null
}

function routerWrapper({ children }) {
  return createElement(
    MemoryRouter,
    { initialEntries: ['/adventure/s1'] },
    createElement(LocationProbe),
    children,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  currentPath = '/'
})


describe('useAdventureSession', () => {
  it('does not restore old banishment markers over a newer party and NPC return snapshot', async () => {
    const away = { session_id: 's1', session_revision: 4, combat_active: false, logs: [], companions: [],
      player: { id: 'hero', class_resources: { world_presence: { status: 'departed', reason: 'banishment' } } },
      game_state: { npcs: [{ id: 'guard', name: 'Guard', banishment: { status: 'departed' } }] } }
    const returned = { ...away, session_revision: 5, player: { id: 'hero', class_resources: {} },
      game_state: { npcs: [{ id: 'guard', name: 'Guard', location_name: 'Mine' }] } }
    gameApi.getSession.mockResolvedValueOnce(away)
    const onLoaded = vi.fn()
    const { result, unmount } = renderHook(() => {
      const revisionSync = useRevisionedSync('s1')
      return useAdventureSession({ sessionId: 's1', onLoaded, revisionSync })
    }, { wrapper: routerWrapper })
    await waitFor(() => expect(result.current.session?.session_revision).toBe(4))
    const oldResponse = deferred()
    gameApi.getSession.mockReturnValueOnce(oldResponse.promise).mockResolvedValueOnce(returned)
    await act(async () => {
      const oldRequest = result.current.loadSession()
      await result.current.loadSession()
      oldResponse.resolve(away)
      await oldRequest
    })
    expect(result.current.session).toEqual(returned)
    expect(result.current.player.class_resources).toEqual({})
    expect(onLoaded).toHaveBeenLastCalledWith(returned)
    expect(onLoaded).toHaveBeenCalledTimes(2)
    unmount()
  })
  it('recovers an initial offline load when the network returns', async () => {
    gameApi.getSession.mockRejectedValueOnce(new Error('Network Error'))
      .mockResolvedValue({ session_id: 's1', session_revision: 2, logs: [] })
    const onError = vi.fn()
    const { result, unmount } = renderHook(() => useAdventureSession({ sessionId: 's1', onError }), { wrapper: routerWrapper })
    await waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
    act(() => window.dispatchEvent(new Event('online')))
    await waitFor(() => expect(result.current.session?.session_revision).toBe(2))
    expect(gameApi.getSession).toHaveBeenCalledTimes(2)
    unmount()
  })

  it('does not retry a permanent permission failure when online returns', async () => {
    gameApi.getSession.mockRejectedValue({ status: 403 })
    const onError = vi.fn()
    const { unmount } = renderHook(() => useAdventureSession({ sessionId: 's1', onError }), { wrapper: routerWrapper })
    await waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
    act(() => window.dispatchEvent(new Event('online')))
    expect(gameApi.getSession).toHaveBeenCalledTimes(1)
    unmount()
  })

  it('retries transient failures with a capped delay and stops after unmount', async () => {
    vi.useFakeTimers()
    gameApi.getSession.mockRejectedValue(new Error('offline'))
    const { unmount } = renderHook(() => useAdventureSession({ sessionId: 's1' }), { wrapper: routerWrapper })
    try {
      await act(async () => { await Promise.resolve() })
      for (const delay of [3000, 6000, 12000, 24000, 30000, 30000]) {
        const before = gameApi.getSession.mock.calls.length
        await act(async () => { await vi.advanceTimersByTimeAsync(delay - 1) })
        expect(gameApi.getSession).toHaveBeenCalledTimes(before)
        await act(async () => { await vi.advanceTimersByTimeAsync(1) })
        expect(gameApi.getSession).toHaveBeenCalledTimes(before + 1)
      }
      unmount()
      const before = gameApi.getSession.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
      expect(gameApi.getSession).toHaveBeenCalledTimes(before)
    } finally { unmount(); vi.useRealTimers() }
  })

  it('applies a confirmed recovery snapshot without another network request', async () => {
    gameApi.getSession.mockResolvedValue({ session_id: 's1', session_revision: 1, logs: [] })
    const onLoaded = vi.fn()
    const { result } = renderHook(() => useAdventureSession({ sessionId: 's1', onLoaded }), { wrapper: routerWrapper })
    await waitFor(() => expect(result.current.session?.session_revision).toBe(1))
    gameApi.getSession.mockRejectedValue(new Error('offline'))
    const snapshot = { session_id: 's1', session_revision: 2, logs: [{ role: 'dm', content: 'Recovered response' }] }
    await act(async () => { await result.current.loadSession({ snapshot, throwOnError: true }) })
    expect(result.current.session).toEqual(snapshot)
    expect(onLoaded).toHaveBeenLastCalledWith(snapshot)
    expect(gameApi.getSession).toHaveBeenCalledTimes(1)
  })
  it('ignores a delayed response after switching to another session', async () => {
    const oldResponse = deferred()
    const onLoaded = vi.fn()
    gameApi.getSession.mockImplementation(sessionId => (
      sessionId === 'old-session'
        ? oldResponse.promise
        : Promise.resolve({
          session_id: 'new-session',
          session_revision: 2,
          combat_active: false,
          player: { id: 'new-player' },
          companions: [],
          logs: [],
        })
    ))

    const { result, rerender } = renderHook(({ sessionId }) => {
      const revisionSync = useRevisionedSync(sessionId)
      return useAdventureSession({ sessionId, onLoaded, revisionSync })
    }, {
      initialProps: { sessionId: 'old-session' },
      wrapper: routerWrapper,
    })
    await waitFor(() => expect(gameApi.getSession).toHaveBeenCalledWith('old-session'))

    rerender({ sessionId: 'new-session' })
    await waitFor(() => expect(result.current.session?.session_id).toBe('new-session'))
    await act(async () => {
      oldResponse.resolve({
        session_id: 'old-session',
        session_revision: 99,
        combat_active: false,
        player: { id: 'old-player' },
        companions: [],
        logs: [],
      })
      await oldResponse.promise
    })

    expect(result.current.session?.session_id).toBe('new-session')
    expect(onLoaded).toHaveBeenCalledTimes(1)
    expect(onLoaded).toHaveBeenCalledWith(expect.objectContaining({ session_id: 'new-session' }))
  })

  it('does not publish loader side effects after unmount', async () => {
    const response = deferred()
    const onLoaded = vi.fn()
    const onError = vi.fn()
    const revisionSync = {
      beginSnapshot: vi.fn(() => 31),
      acceptSnapshot: vi.fn(),
      cancelSnapshot: vi.fn(),
    }
    gameApi.getSession.mockReturnValue(response.promise)
    const { unmount } = renderHook(() => useAdventureSession({
      sessionId: 'unmounted-session', onLoaded, onError, revisionSync,
    }), { wrapper: routerWrapper })
    await waitFor(() => expect(gameApi.getSession).toHaveBeenCalled())

    unmount()
    await act(async () => {
      response.resolve({
        session_id: 'unmounted-session',
        combat_active: false,
        player: null,
        companions: [],
        logs: [],
      })
      await response.promise
    })

    expect(onLoaded).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
    expect(revisionSync.cancelSnapshot).toHaveBeenCalledWith(31)
  })

  it('loads legacy snapshots before a baseline but rejects them after versioned rollout', async () => {
    const legacy = {
      session_id: 'rollout-session',
      combat_active: false,
      player: { id: 'legacy-player' },
      companions: [],
      logs: [],
    }
    gameApi.getSession.mockResolvedValue(legacy)
    const { result } = renderHook(() => {
      const revisionSync = useRevisionedSync('rollout-session')
      return useAdventureSession({ sessionId: 'rollout-session', revisionSync })
    }, { wrapper: routerWrapper })
    await waitFor(() => expect(result.current.player?.id).toBe('legacy-player'))

    gameApi.getSession.mockResolvedValueOnce({
      ...legacy,
      session_revision: 5,
      player: { id: 'versioned-player' },
    })
    await act(async () => { await result.current.loadSession() })
    expect(result.current.player?.id).toBe('versioned-player')

    gameApi.getSession.mockResolvedValueOnce({
      ...legacy,
      player: { id: 'stale-legacy-player' },
    })
    let staleResult
    await act(async () => { staleResult = await result.current.loadSession() })

    expect(staleResult).toBeNull()
    expect(result.current.player?.id).toBe('versioned-player')
  })

  it('does not apply or publish a snapshot rejected by revision ordering', async () => {
    const onLoaded = vi.fn()
    const revisionSync = {
      beginSnapshot: vi.fn(() => 3),
      acceptSnapshot: vi.fn(() => ({ accepted: false, reason: 'superseded_request' })),
    }
    gameApi.getSession.mockResolvedValue({
      session_id: 'stale',
      session_revision: 4,
      combat_active: true,
      player: { id: 'stale-player' },
      companions: [],
      logs: [],
    })

    const { result } = renderHook(() => useAdventureSession({
      sessionId: 's-stale',
      onLoaded,
      revisionSync,
    }), { wrapper: routerWrapper })

    await waitFor(() => expect(revisionSync.acceptSnapshot).toHaveBeenCalledWith({
      domain: 'session',
      resource: 'session',
      revision: 4,
      requestToken: 3,
    }))
    expect(result.current.session).toBeNull()
    expect(onLoaded).not.toHaveBeenCalled()
    expect(currentPath).toBe('/adventure/s1')
  })

  it('mount 时自动加载，写入 session/player/companions', async () => {
    gameApi.getSession.mockResolvedValue({
      session_id: 's1',
      combat_active: false,
      player: { id: 'p1', name: '战士' },
      companions: [{ id: 'c1', name: '法师' }],
      logs: [],
    })

    const { result } = renderHook(() =>
      useAdventureSession({ sessionId: 's1' }), { wrapper: routerWrapper }
    )

    await waitFor(() => expect(result.current.session).not.toBeNull())
    expect(result.current.player).toEqual({ id: 'p1', name: '战士' })
    expect(result.current.companions).toHaveLength(1)
    expect(currentPath).toBe('/adventure/s1')
  })

  it('combat_active=true 时自动 navigate 到 /combat/{id}', async () => {
    gameApi.getSession.mockResolvedValue({
      session_id: 's2',
      combat_active: true,
      player: null,
      companions: [],
      logs: [],
    })

    renderHook(() => useAdventureSession({ sessionId: 's2' }), { wrapper: routerWrapper })

    await waitFor(() => expect(currentPath).toBe('/combat/s2'))
  })

  it('调用 onLoaded 回调，传入 session 数据', async () => {
    const onLoaded = vi.fn()
    gameApi.getSession.mockResolvedValue({
      session_id: 's3',
      combat_active: false,
      player: null,
      companions: [],
      logs: [{ id: 'l1', role: 'dm', content: '...', log_type: 'narrative' }],
    })

    renderHook(() => useAdventureSession({ sessionId: 's3', onLoaded }), { wrapper: routerWrapper })

    await waitFor(() => expect(onLoaded).toHaveBeenCalled())
    const data = onLoaded.mock.calls[0][0]
    expect(data.session_id).toBe('s3')
    expect(data.logs).toHaveLength(1)
  })

  it('combat_active=true 时不调 onLoaded（已经跳转走了）', async () => {
    const onLoaded = vi.fn()
    gameApi.getSession.mockResolvedValue({
      session_id: 's4',
      combat_active: true,
      player: null, companions: [], logs: [],
    })
    renderHook(() => useAdventureSession({ sessionId: 's4', onLoaded }), { wrapper: routerWrapper })
    await waitFor(() => expect(currentPath).toBe('/combat/s4'))
    expect(onLoaded).not.toHaveBeenCalled()
  })

  it('getSession 抛异常 → 调 onError 回调', async () => {
    const onError = vi.fn()
    gameApi.getSession.mockRejectedValue(new Error('boom'))

    renderHook(() => useAdventureSession({ sessionId: 's5', onError }), { wrapper: routerWrapper })

    await waitFor(() => expect(onError).toHaveBeenCalled())
    expect(onError.mock.calls[0][0]).toBeInstanceOf(Error)
  })

  it('cancels its snapshot token when the session request fails', async () => {
    const onError = vi.fn()
    const revisionSync = {
      beginSnapshot: vi.fn(() => 41),
      acceptSnapshot: vi.fn(),
      cancelSnapshot: vi.fn(),
    }
    gameApi.getSession.mockRejectedValue(new Error('offline'))

    renderHook(() => useAdventureSession({
      sessionId: 'failed-session', onError, revisionSync,
    }), { wrapper: routerWrapper })

    await waitFor(() => expect(onError).toHaveBeenCalled())
    expect(revisionSync.cancelSnapshot).toHaveBeenCalledWith(41)
    expect(revisionSync.acceptSnapshot).not.toHaveBeenCalled()
  })

  it('暴露的 loadSession 可以手动重新加载', async () => {
    gameApi.getSession.mockResolvedValue({
      session_id: 's6',
      combat_active: false,
      player: null, companions: [], logs: [],
    })

    const { result } = renderHook(() => useAdventureSession({ sessionId: 's6' }), { wrapper: routerWrapper })
    await waitFor(() => expect(result.current.session).not.toBeNull())

    expect(gameApi.getSession).toHaveBeenCalledTimes(1)
    await result.current.loadSession()
    expect(gameApi.getSession).toHaveBeenCalledTimes(2)
  })

  it('returns accepted data and rethrows recovery errors after onError', async () => {
    const onError = vi.fn()
    const accepted = {
      session_id: 's7',
      session_revision: 7,
      combat_active: false,
      player: null,
      companions: [],
      logs: [],
    }
    gameApi.getSession.mockResolvedValue(accepted)

    const { result } = renderHook(() => useAdventureSession({ sessionId: 's7', onError }), {
      wrapper: routerWrapper,
    })
    await waitFor(() => expect(result.current.session).toEqual(accepted))

    gameApi.getSession.mockRejectedValueOnce(new Error('recovery failed'))
    await act(async () => {
      await expect(result.current.loadSession({ throwOnError: true })).rejects.toThrow(
        'recovery failed',
      )
    })

    expect(onError).toHaveBeenCalledWith(expect.objectContaining({ message: 'recovery failed' }))
  })
})
