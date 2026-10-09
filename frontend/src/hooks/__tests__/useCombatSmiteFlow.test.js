import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
const { smite } = vi.hoisted(() => ({ smite: vi.fn() }))
vi.mock('../../api/client', () => ({ gameApi: { smite } }))
import { useCombatSmiteFlow } from '../useCombatSmiteFlow'

function props(overrides = {}) {
  return { sessionId: 'session', playerId: 'paladin',
    combat: { combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'paladin' }] },
    smitePrompt: { show: true, pendingSmiteId: 'hit', targetId: 'enemy', turnToken: '1:0:paladin' },
    isProcessing: false, processingRef: { current: false }, setIsProcessing: vi.fn(),
    setError: vi.fn(), setSmitePrompt: vi.fn(), setPlayerSpellSlots: vi.fn(),
    setTurnState: vi.fn(), setCombat: vi.fn(), setCombatOver: vi.fn(),
    loadCombatSnapshot: vi.fn().mockResolvedValue({}), showDice: vi.fn(), addLog: vi.fn(), ...overrides }
}

describe('Smite command recovery', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.resetAllMocks()
    smite.mockResolvedValue({ damage_roll: { rolls: [3, 4], total: 7 }, remaining_slots: { '1st': 1 }, turn_state: {} })
  })

  it('sends a decline choice and refreshes without rolling or spending', async () => {
    smite.mockResolvedValue({ declined: true, turn_state: {}, remaining_slots: { '1st': 2 } })
    const deps = props()
    const hook = renderHook(() => useCombatSmiteFlow(deps))
    await act(async () => { await hook.result.current.handleCancelSmite() })
    expect(smite).toHaveBeenCalledWith('session', {
      character_id: 'paladin', combat_id: 'battle', expected_turn_token: '1:0:paladin',
      pending_smite_id: 'hit', decline: true, slot_level: null,
    })
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(deps.setSmitePrompt).toHaveBeenCalledWith(null)
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('deduplicates rapid clicks while waiting', async () => {
    let resolve
    smite.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const deps = props()
    const hook = renderHook(() => useCombatSmiteFlow(deps))
    let first
    act(() => { first = hook.result.current.handleSmite(1) })
    await act(async () => { await hook.result.current.handleSmite(2) })
    expect(smite).toHaveBeenCalledTimes(1)
    await act(async () => { resolve({ declined: true }); await first })
    expect(deps.processingRef.current).toBe(false)
  })

  it('restores the exact original choice after a lost response and remount', async () => {
    smite.mockRejectedValueOnce(new Error('lost response'))
    const first = renderHook(() => useCombatSmiteFlow(props()))
    await act(async () => { await first.result.current.handleSmite(1) })
    const original = smite.mock.calls[0][1]
    expect(first.result.current.smiteRetryPending).toBe(true)
    first.unmount()
    // The server may have completed the choice: no pending hit remains in its snapshot.
    const deps = props({ smitePrompt: null })
    const restored = renderHook(() => useCombatSmiteFlow(deps))
    expect(restored.result.current.smiteRecoveryPrompt?.pendingSmiteId).toBe('hit')
    await act(async () => { await restored.result.current.handleSmite(5) })
    expect(smite.mock.calls[1][1]).toEqual(original)
    expect(restored.result.current.smiteNeedsRecovery).toBe(false)
    expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', rolls: [3, 4], result: 7 }))
  })

  it('retains uncertain declines so retry cannot switch to spending', async () => {
    smite.mockRejectedValueOnce(new Error('offline'))
    const hook = renderHook(() => useCombatSmiteFlow(props()))
    await act(async () => { await hook.result.current.handleCancelSmite() })
    await act(async () => { await hook.result.current.handleSmite(1) })
    expect(smite.mock.calls[1][1]).toEqual(smite.mock.calls[0][1])
    expect(smite.mock.calls[1][1].decline).toBe(true)
  })

  it('clears a definitively rejected choice so another available slot can be selected', async () => {
    smite.mockRejectedValueOnce(Object.assign(new Error('no slot'), { status: 400 }))
    const deps = props()
    const hook = renderHook(() => useCombatSmiteFlow(deps))
    await act(async () => { await hook.result.current.handleSmite(1) })
    expect(hook.result.current.smiteRetryPending).toBe(false)
    await act(async () => { await hook.result.current.handleSmite(2) })
    expect(smite.mock.calls[1][1].slot_level).toBe(2)
  })

  it('does not apply a late response to another selected actor', async () => {
    let resolve
    smite.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const deps = props()
    const hook = renderHook(value => useCombatSmiteFlow(value), { initialProps: deps })
    let first
    act(() => { first = hook.result.current.handleSmite(1) })
    hook.rerender({ ...deps, playerId: 'other', smitePrompt: null })
    await act(async () => { resolve({ remaining_slots: { '1st': 0 }, damage_roll: { rolls: [1, 1], total: 2 } }); await first })
    expect(deps.setPlayerSpellSlots).not.toHaveBeenCalled()
    expect(deps.showDice).not.toHaveBeenCalled()
    expect(deps.loadCombatSnapshot).not.toHaveBeenCalled()
  })
})
