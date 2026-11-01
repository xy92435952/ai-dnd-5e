import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
vi.mock('../../api/client', () => ({ gameApi: { rest: vi.fn(), restHitDie: vi.fn() } }))
import { gameApi } from '../../api/client'
import { restCommandKey, useRestCommands } from '../useRestCommands'

const done = { rest_type: 'long', status: 'completed', elapsed_minutes: 480, characters: [] }
function deps(overrides = {}) {
  return { sessionId: 'session', userId: 'one', revision: 4, isLoading: false, blockedReason: '',
    setError: vi.fn(), setIsLoading: vi.fn(), setRestOpen: vi.fn(), loadSession: vi.fn().mockResolvedValue({}),
    onResult: vi.fn(), ...overrides }
}
beforeEach(() => { vi.resetAllMocks(); sessionStorage.clear() })

describe('persistent rest recovery', () => {
  it('does not submit on remount; restores the entire original rest after an unknown response', async () => {
    gameApi.rest.mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue(done)
    const options = { hit_dice: { hero: 1 }, proposal_id: 'proposal' }
    const d = deps()
    const first = renderHook(() => useRestCommands(d))
    await act(async () => first.result.current.handleRest('short', options))
    const original = gameApi.rest.mock.calls[0]
    expect(original[2]).toMatchObject({ ...options, expected_revision: 4, request_id: expect.any(String) })
    options.hit_dice.hero = 9
    await act(async () => first.result.current.handleRest('long'))
    expect(gameApi.rest).toHaveBeenCalledTimes(1)
    first.unmount()
    const reload = renderHook(() => useRestCommands(deps({ revision: 99, blockedReason: '长休不可用' })))
    expect(gameApi.rest).toHaveBeenCalledTimes(1)
    expect(reload.result.current.restCommandPending.payload.hit_dice).toEqual({ hero: 1 })
    await act(async () => reload.result.current.retryRestCommand())
    expect(gameApi.rest.mock.calls[1]).toEqual(original)
    expect(reload.result.current.restCommandPending).toBeNull()
    expect(reload.result.current.restResult).toEqual(done)
    reload.unmount()
    const next = renderHook(() => useRestCommands(deps()))
    expect(next.result.current.restResult).toEqual(done)
    await act(async () => next.result.current.dismissRestResult())
    expect(sessionStorage.getItem(restCommandKey('session', 'one'))).toBeNull()
  })

  it('keeps original dice identity when the rest window or selected actor changes', async () => {
    gameApi.restHitDie.mockRejectedValueOnce(new Error('timeout')).mockResolvedValue({
      character_id: 'hero', name: '骑士', hp_current: 8, hp_max: 20, hit_die_rolls: [4], hit_dice_remaining: 1,
    })
    const first = renderHook(() => useRestCommands(deps()))
    await act(async () => first.result.current.handleRestHitDie('old-rest', 'hero'))
    const original = gameApi.restHitDie.mock.calls[0]
    first.unmount()
    const next = renderHook(() => useRestCommands(deps({ revision: 9 })))
    await act(async () => next.result.current.handleRestHitDie('new-rest', 'different'))
    expect(gameApi.restHitDie).toHaveBeenCalledTimes(1)
    await act(async () => next.result.current.retryRestCommand())
    expect(gameApi.restHitDie.mock.calls[1]).toEqual(original)
    expect(next.result.current.restResult).toMatchObject({ kind: 'hit_die', characters: [{ character_id: 'hero' }] })
  })

  it('retains the receipt if POST succeeds but loading the current state fails', async () => {
    gameApi.rest.mockResolvedValue(done)
    const d = deps({ loadSession: vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue({}) })
    const h = renderHook(() => useRestCommands(d))
    await act(async () => h.result.current.handleRest('long'))
    expect(h.result.current.restResult).toEqual(done)
    expect(h.result.current.restCommandPending).not.toBeNull()
    await act(async () => h.result.current.retryRestCommand())
    expect(gameApi.rest.mock.calls[0]).toEqual(gameApi.rest.mock.calls[1])
    expect(h.result.current.restCommandPending).toBeNull()
    expect(d.loadSession).toHaveBeenCalledWith({ throwOnError: true })
  })

  it.each([400, 403, 404, 409, 410, 422])('clears a definite %s rejection and refreshes without silently starting a new command', async status => {
    gameApi.rest.mockRejectedValue(Object.assign(new Error('原操作无法执行或已归档'), { status }))
    const d = deps()
    const h = renderHook(() => useRestCommands(d))
    await act(async () => h.result.current.handleRest('long'))
    expect(h.result.current.restCommandPending).toBeNull()
    expect(d.loadSession).toHaveBeenCalledOnce()
    expect(gameApi.rest).toHaveBeenCalledOnce()
    expect(d.setError).toHaveBeenLastCalledWith('原操作无法执行或已归档')
  })

  it.each([401, 429, 500, 503])('keeps the original request after an uncertain %s', async status => {
    gameApi.rest.mockRejectedValue(Object.assign(new Error('unavailable'), { status }))
    const h = renderHook(() => useRestCommands(deps()))
    await act(async () => h.result.current.handleRest('long'))
    expect(h.result.current.restCommandPending).not.toBeNull()
  })

  it('isolates a pending command by user and campaign; malformed storage never submits', async () => {
    gameApi.rest.mockRejectedValue(new Error('offline'))
    const h = renderHook(d => useRestCommands(d), { initialProps: deps() })
    await act(async () => h.result.current.handleRest('long'))
    h.rerender(deps({ userId: 'two' }))
    expect(h.result.current.restCommandPending).toBeNull()
    h.rerender(deps({ sessionId: 'different' }))
    expect(h.result.current.restCommandPending).toBeNull()
    h.rerender(deps())
    expect(h.result.current.restCommandPending).not.toBeNull()
    h.unmount()
    sessionStorage.setItem(restCommandKey('session', 'one'), '{invalid')
    const bad = renderHook(() => useRestCommands(deps()))
    await act(async () => bad.result.current.retryRestCommand())
    expect(gameApi.rest).toHaveBeenCalledOnce()
  })

  it('guards simultaneous clicks and ignores old-account responses in the current UI', async () => {
    let resolve
    gameApi.rest.mockImplementation(() => new Promise(r => { resolve = r }))
    const original = deps()
    const h = renderHook(d => useRestCommands(d), { initialProps: original })
    let first
    await act(async () => { first = h.result.current.handleRest('long') })
    await act(async () => h.result.current.handleRest('long'))
    expect(gameApi.rest).toHaveBeenCalledOnce()
    const other = deps({ userId: 'two' })
    h.rerender(other)
    await act(async () => { resolve(done); await first })
    expect(other.onResult).not.toHaveBeenCalled()
    expect(original.onResult).not.toHaveBeenCalled()
    expect(h.result.current.restResult).toBeNull()
  })
})
