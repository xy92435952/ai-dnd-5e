import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { gameApi } from '../../api/client'
import { useSpellConsentCommand } from '../useSpellConsentCommand'

vi.mock('../../api/client', () => ({ gameApi: { spellConsent: vi.fn() } }))
const choice = { caster_id: 'caster', target_id: 'target', action: 'accept', expected_version: 1 }
const options = { sessionId: 'session', combatId: 'combat', userId: 'recipient' }

beforeEach(() => { sessionStorage.clear(); vi.clearAllMocks() })

describe('spell willingness recovery', () => {
  it('saves the original command across unmount, refresh and a lost response', async () => {
    const loadCombat = vi.fn().mockResolvedValue({ spell_consents: [] })
    gameApi.spellConsent.mockRejectedValueOnce(new Error('Failed to fetch')).mockResolvedValue({ status: 'accepted' })
    const first = renderHook(() => useSpellConsentCommand({ ...options, loadCombat }))
    await act(() => first.result.current.execute(choice))
    const body = gameApi.spellConsent.mock.calls[0][1]
    expect(first.result.current.needsRecovery).toBe(true)
    first.unmount()
    const second = renderHook(() => useSpellConsentCommand({ ...options, loadCombat }))
    expect(second.result.current.needsRecovery).toBe(true)
    expect(gameApi.spellConsent).toHaveBeenCalledTimes(1)
    await act(() => second.result.current.execute({ ...choice, action: 'revoke' }))
    expect(gameApi.spellConsent).toHaveBeenCalledTimes(1)
    await act(() => second.result.current.execute())
    expect(gameApi.spellConsent).toHaveBeenLastCalledWith('session', body)
    expect(second.result.current.needsRecovery).toBe(false)
    expect(loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('keeps recovery when the acknowledgement succeeded but snapshot refresh failed', async () => {
    gameApi.spellConsent.mockResolvedValue({ status: 'accepted' })
    const loadCombat = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue({})
    const { result } = renderHook(() => useSpellConsentCommand({ ...options, loadCombat }))
    await act(() => result.current.execute(choice))
    expect(result.current.needsRecovery).toBe(true)
    await act(() => result.current.execute())
    expect(gameApi.spellConsent.mock.calls[0][1]).toEqual(gameApi.spellConsent.mock.calls[1][1])
    expect(result.current.needsRecovery).toBe(false)
  })

  it.each([403, 409])('clears rejected intent and refreshes control/version on %s', async status => {
    gameApi.spellConsent.mockRejectedValue(Object.assign(new Error('control changed'), { status }))
    const loadCombat = vi.fn().mockResolvedValue({})
    const { result } = renderHook(() => useSpellConsentCommand({ ...options, loadCombat }))
    await act(() => result.current.execute(choice))
    expect(result.current.needsRecovery).toBe(false)
    expect(result.current.error).toContain('control changed')
    expect(loadCombat).toHaveBeenCalledOnce()
  })

  it('blocks duplicate clicks and isolates another user or combat from stored choices', async () => {
    let reject
    gameApi.spellConsent.mockReturnValue(new Promise((_, fail) => { reject = fail }))
    const props = { ...options, loadCombat: vi.fn().mockResolvedValue({}) }
    const { result, rerender } = renderHook(p => useSpellConsentCommand(p), { initialProps: props })
    let pending
    act(() => { pending = result.current.execute(choice); result.current.execute(choice) })
    expect(gameApi.spellConsent).toHaveBeenCalledOnce()
    await act(async () => { reject(new Error('offline')); await pending })
    expect(result.current.needsRecovery).toBe(true)
    rerender({ ...props, userId: 'other' })
    expect(result.current.needsRecovery).toBe(false)
    rerender({ ...props, combatId: 'next-combat' })
    expect(result.current.needsRecovery).toBe(false)
  })
})
