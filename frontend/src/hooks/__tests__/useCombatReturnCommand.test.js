import { act, renderHook } from '@testing-library/react'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { useCombatReturnCommand, hasUnconfirmedReturnCommand } from '../useCombatReturnCommand'

beforeEach(() => sessionStorage.clear())
afterEach(() => vi.restoreAllMocks())

function options(overrides = {}) {
  return { kind: 'concentration', sessionId: 's', combatId: 'c', actorId: 'hero',
    send: vi.fn().mockResolvedValue({ combat_over: false }),
    loadCombat: vi.fn().mockResolvedValue({ combat: { combat_id: 'c' } }),
    onResult: vi.fn(), setError: vi.fn(), processingRef: { current: false },
    setIsProcessing: vi.fn(), ...overrides }
}

describe('useCombatReturnCommand', () => {
  it('recovers the original request after a lost response and remount, even in a newer battle', async () => {
    const opts = options({ send: vi.fn().mockRejectedValue(new Error('network lost')) })
    const first = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => first.result.current.execute())
    const body = opts.send.mock.calls[0][0]
    expect(body).toEqual({ request_id: expect.any(String), combat_id: 'c', character_id: 'hero' })
    expect(first.result.current.needsRecovery).toBe(true)
    expect(hasUnconfirmedReturnCommand('s', 'hero')).toBe(true)
    first.unmount()
    const next = options({ combatId: 'new' })
    const second = renderHook(() => useCombatReturnCommand(next))
    await act(async () => second.result.current.execute())
    expect(next.send).toHaveBeenCalledWith(body)
    expect(next.loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(second.result.current.needsRecovery).toBe(false)
    expect(hasUnconfirmedReturnCommand('s', 'hero')).toBe(false)
  })

  it('retains the same command when its response arrives but refreshing the board fails', async () => {
    const opts = options({ loadCombat: vi.fn().mockRejectedValueOnce(new Error('read failed'))
      .mockResolvedValue({ combat: { combat_id: 'c' } }) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => result.current.execute())
    expect(result.current.needsRecovery).toBe(true)
    expect(opts.onResult).not.toHaveBeenCalled()
    await act(async () => result.current.execute())
    expect(opts.send.mock.calls[0][0]).toEqual(opts.send.mock.calls[1][0])
    expect(result.current.needsRecovery).toBe(false)
  })

  it('recovers the original caster even when the snapshot switches control to a returned target', async () => {
    const opts = options({ send: vi.fn().mockRejectedValueOnce(new Error('network'))
      .mockResolvedValue({ combat_over: false }) })
    const { result, rerender } = renderHook(({ actorId }) => useCombatReturnCommand({ ...opts, actorId }),
      { initialProps: { actorId: 'hero' } })
    await act(async () => result.current.execute())
    const original = opts.send.mock.calls[0][0]
    rerender({ actorId: 'returned-target' })
    expect(result.current.needsRecovery).toBe(true)
    expect(hasUnconfirmedReturnCommand('s')).toBe(true)
    await act(async () => result.current.execute())
    expect(opts.send.mock.calls[1][0]).toEqual(original)
    expect(opts.send.mock.calls[1][0].character_id).toBe('hero')
    expect(result.current.needsRecovery).toBe(false)
  })

  it('finishes receipt confirmation when the refresh itself selects another controlled actor', async () => {
    const opts = options()
    const hook = renderHook(({ actorId }) => useCombatReturnCommand({ ...opts, actorId }),
      { initialProps: { actorId: 'hero' } })
    opts.loadCombat.mockImplementation(async () => {
      hook.rerender({ actorId: 'returned-target' })
      return { combat: { combat_id: 'c' } }
    })
    await act(async () => hook.result.current.execute())
    expect(hook.result.current.needsRecovery).toBe(false)
    expect(opts.onResult).toHaveBeenCalledOnce()
    expect(hasUnconfirmedReturnCommand('s')).toBe(false)
  })

  it('retains a placement-only end request while permitting actions that free the board', async () => {
    const opts = options({ kind: 'end', actorId: null,
      send: vi.fn().mockResolvedValueOnce({ pending_return_placement: true })
        .mockResolvedValue({ combat_over: true }) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => result.current.execute())
    expect(result.current.waitingPlacement).toBe(true)
    expect(result.current.needsRecovery).toBe(true)
    expect(hasUnconfirmedReturnCommand('s', 'hero')).toBe(false)
    await act(async () => result.current.execute())
    expect(opts.send.mock.calls[1][0]).toEqual(opts.send.mock.calls[0][0])
    expect(result.current.waitingPlacement).toBe(false)
  })

  it('unlocks normal reaction handling after the server confirms a pending child', async () => {
    const opts = options({ send: vi.fn().mockResolvedValue({ reaction_prompt: { id: 'child' } }) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => result.current.execute())
    expect(result.current.needsRecovery).toBe(false)
    expect(hasUnconfirmedReturnCommand('s', 'hero')).toBe(false)
    expect(opts.onResult).toHaveBeenCalledWith({ reaction_prompt: { id: 'child' } }, { combat: { combat_id: 'c' } })
  })

  it('blocks duplicate clicks before a render or response', async () => {
    let resolve
    const opts = options({ send: vi.fn(() => new Promise(r => { resolve = r })) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => {
      const pending = result.current.execute()
      await result.current.execute()
      expect(opts.send).toHaveBeenCalledTimes(1)
      expect(opts.processingRef.current).toBe(true)
      resolve({ combat_over: false })
      await pending
    })
    expect(opts.processingRef.current).toBe(false)
  })

  it.each([403, 409, 422])('clears a definitively rejected %s request', async status => {
    const opts = options({ send: vi.fn().mockRejectedValue({ status, message: 'rejected' }) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => result.current.execute())
    expect(result.current.needsRecovery).toBe(false)
    expect(hasUnconfirmedReturnCommand('s', 'hero')).toBe(false)
  })

  it.each([408, 429, 500])('preserves an uncertain %s request', async status => {
    const opts = options({ send: vi.fn().mockRejectedValue({ response: { status }, message: 'try later' }) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => result.current.execute())
    expect(result.current.needsRecovery).toBe(true)
    expect(hasUnconfirmedReturnCommand('s', 'hero')).toBe(true)
  })

  it('uses memory for both recovery and action guards if storage writes are denied', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('denied') })
    const opts = options({ sessionId: 'denied', send: vi.fn().mockRejectedValueOnce(new Error('network'))
      .mockResolvedValue({ combat_over: false }) })
    const { result } = renderHook(() => useCombatReturnCommand(opts))
    await act(async () => result.current.execute())
    expect(hasUnconfirmedReturnCommand('denied', 'hero')).toBe(true)
    await act(async () => result.current.execute())
    expect(opts.send.mock.calls[0][0]).toEqual(opts.send.mock.calls[1][0])
    expect(hasUnconfirmedReturnCommand('denied', 'hero')).toBe(false)
  })

  it('ignores a late old-session result and preserves its original request for recovery', async () => {
    let resolve
    const opts = options({ send: vi.fn(() => new Promise(r => { resolve = r })) })
    const { result, rerender } = renderHook(({ sessionId }) => useCombatReturnCommand({ ...opts, sessionId }),
      { initialProps: { sessionId: 'old' } })
    let pending
    act(() => { pending = result.current.execute() })
    rerender({ sessionId: 'new' })
    expect(opts.processingRef.current).toBe(false)
    await act(async () => { resolve({ combat_over: true }); await pending })
    expect(opts.loadCombat).not.toHaveBeenCalled()
    expect(opts.onResult).not.toHaveBeenCalled()
    expect(result.current.needsRecovery).toBe(false)
    expect(hasUnconfirmedReturnCommand('old', 'hero')).toBe(true)
  })

  it('does not unlock a new-session request when an old-session request finishes late', async () => {
    let resolveOld, resolveNew
    const opts = options({ send: vi.fn().mockImplementationOnce(() => new Promise(r => { resolveOld = r }))
      .mockImplementationOnce(() => new Promise(r => { resolveNew = r })) })
    const { result, rerender } = renderHook(({ sessionId }) => useCombatReturnCommand({ ...opts, sessionId }),
      { initialProps: { sessionId: 'old' } })
    let old, next
    act(() => { old = result.current.execute() })
    rerender({ sessionId: 'new' })
    act(() => { next = result.current.execute() })
    await act(async () => { resolveOld({ combat_over: true }); await old })
    expect(opts.processingRef.current).toBe(true)
    expect(opts.loadCombat).not.toHaveBeenCalled()
    await act(async () => { resolveNew({ combat_over: false }); await next })
    expect(opts.processingRef.current).toBe(false)
    expect(opts.onResult).toHaveBeenCalledTimes(1)
  })
})
