import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { useRevisionedSync } from '../useRevisionedSync'

describe('useRevisionedSync', () => {
  it('applies ordinary events synchronously and drops duplicate event IDs', () => {
    const applied = []
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => {
      result.current.dispatchEvent(
        { type: 'dm_responded', event_id: 'session-1', session_revision: 1 },
        { apply: event => applied.push(event.event_id) },
      )
      result.current.dispatchEvent(
        { type: 'dm_responded', event_id: 'session-1', session_revision: 1 },
        { apply: event => applied.push(event.event_id) },
      )
    })

    expect(applied).toEqual(['session-1'])
    expect(result.current.syncStatus.session.state).toBe('ready')
  })

  it('single-flights a combat gap and replays the matching event once', async () => {
    const applied = []
    const refresh = vi.fn(async () => ({ combat_revision: 4 }))
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    act(() => {
      for (let index = 0; index < 2; index += 1) {
        result.current.dispatchEvent(
          { type: 'combat_update', event_id: 'gap-4', combat_revision: 4 },
          { apply: event => applied.push(event.event_id), refresh },
        )
      }
    })

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(applied).toEqual(['gap-4']))
    expect(result.current.isDomainBlocked('combat')).toBe(false)
  })

  it('retries once when the first snapshot still has a buffered event ahead', async () => {
    const applied = []
    const refresh = vi.fn()
      .mockResolvedValueOnce({ combat_revision: 4 })
      .mockResolvedValueOnce({ combat_revision: 6 })
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'gap-4', combat_revision: 4 },
        { apply: event => applied.push(event.event_id), refresh },
      )
      result.current.dispatchEvent(
        { type: 'turn_changed', event_id: 'gap-6', combat_revision: 6 },
        { apply: event => applied.push(event.event_id), refresh },
      )
    })

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(applied).toEqual(['gap-4', 'gap-6']))
    expect(result.current.syncStatus.combat.state).toBe('ready')
  })

  it('enters an error state when two snapshots remain behind the buffer', async () => {
    const refresh = vi.fn(async () => ({ combat_revision: 2 }))
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'gap-5', combat_revision: 5 },
        { apply: vi.fn(), refresh },
      )
    })

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('error'))
    expect(result.current.isDomainBlocked('combat')).toBe(true)
  })

  it('blocks the failed domain when a refresh rejects', async () => {
    const refresh = vi.fn(async () => {
      throw new Error('combat refresh failed')
    })
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'gap-4', combat_revision: 4 },
        { apply: vi.fn(), refresh },
      )
    })

    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('error'))
    expect(result.current.syncStatus.combat.message).toContain('combat refresh failed')
    expect(result.current.isDomainBlocked('combat')).toBe(true)
  })

  it('accepts snapshot batches as one loader decision', () => {
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    let accepted

    act(() => {
      accepted = result.current.acceptSnapshotBatch([
        { domain: 'combat', resource: 'combat', revision: 3, requestToken: 1 },
        { domain: 'session', resource: 'session', revision: 7, requestToken: 1 },
      ])
    })

    expect(accepted.accepted).toBe(true)
    expect(accepted.results).toHaveLength(2)
  })

  it('resets ordering and visible errors when the session changes', async () => {
    const { result, rerender } = renderHook(
      ({ sessionId }) => useRevisionedSync(sessionId),
      { initialProps: { sessionId: 'session-1' } },
    )

    act(() => result.current.acceptSnapshot({
      domain: 'session', resource: 'session', revision: 8, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'member_joined', event_id: 'legacy', members: [] },
        { apply: vi.fn(), refresh: vi.fn().mockRejectedValue(new Error('offline')) },
      )
    })
    await waitFor(() => expect(result.current.syncStatus.session.state).toBe('error'))

    rerender({ sessionId: 'session-2' })

    await waitFor(() => expect(result.current.syncStatus.session.state).toBe('ready'))
    const applied = vi.fn()
    act(() => {
      result.current.dispatchEvent(
        { type: 'member_joined', event_id: 'legacy', members: [] },
        { apply: applied },
      )
    })
    expect(applied).toHaveBeenCalledTimes(1)
  })
})
