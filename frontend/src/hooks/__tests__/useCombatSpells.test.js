import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'

const { getSpellsMock } = vi.hoisted(() => ({
  getSpellsMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    getSpells: getSpellsMock,
  },
}))

import { useCombatSpells } from '../useCombatSpells'

describe('useCombatSpells', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })
  afterEach(() => { vi.useRealTimers() })

  it('loads spells and falls back to an empty list', async () => {
    getSpellsMock.mockResolvedValue([{ name: 'Fire Bolt' }])

    const { result } = renderHook(() => useCombatSpells('sess-1'))

    await waitFor(() => expect(result.current).toEqual([{ name: 'Fire Bolt' }]))
  })

  it('keeps empty spells when loading fails', async () => {
    getSpellsMock.mockRejectedValue(new Error('offline'))

    const { result } = renderHook(() => useCombatSpells('sess-1'))

    await waitFor(() => expect(getSpellsMock).toHaveBeenCalled())
    expect(result.current).toEqual([])
  })

  it('recovers the catalog after restart with backoff and stops after success', async () => {
    vi.useFakeTimers()
    getSpellsMock.mockRejectedValueOnce({response:{status:502}})
      .mockRejectedValueOnce(new Error('offline')).mockResolvedValue([{name:'Mage Armor'}])
    const {result, unmount} = renderHook(() => useCombatSpells('sess-1'))
    await act(() => vi.advanceTimersByTimeAsync(1000))
    expect(getSpellsMock).toHaveBeenCalledTimes(2)
    await act(() => vi.advanceTimersByTimeAsync(2000))
    expect(result.current).toEqual([{name:'Mage Armor'}])
    await act(() => vi.advanceTimersByTimeAsync(30000))
    expect(getSpellsMock).toHaveBeenCalledTimes(3)
    unmount()
  })

  it('retries online without overlapping requests and discards a response after unmount', async () => {
    vi.useFakeTimers()
    let resolve
    getSpellsMock.mockRejectedValueOnce(new Error('offline'))
      .mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const {result, unmount} = renderHook(() => useCombatSpells('sess-1'))
    await act(() => vi.advanceTimersByTimeAsync(0))
    await act(async () => {
      window.dispatchEvent(new Event('online'))
      window.dispatchEvent(new Event('focus'))
    })
    expect(getSpellsMock).toHaveBeenCalledTimes(2)
    unmount()
    await act(async () => { resolve([{name:'Late'}]); await vi.advanceTimersByTimeAsync(30000) })
    expect(result.current).toEqual([])
    expect(getSpellsMock).toHaveBeenCalledTimes(2)
  })

  it('does not repeatedly request a forbidden catalog', async () => {
    vi.useFakeTimers()
    getSpellsMock.mockRejectedValue({response:{status:403}})
    const {unmount} = renderHook(() => useCombatSpells('sess-1'))
    await act(() => vi.advanceTimersByTimeAsync(30000))
    expect(getSpellsMock).toHaveBeenCalledTimes(1)
    unmount()
  })
})
