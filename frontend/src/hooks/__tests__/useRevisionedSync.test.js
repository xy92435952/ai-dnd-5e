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

  it('recovers a missed committed event from revision 3 to 5 exactly once', async () => {
    const appliedEvents = []
    const refresh = vi.fn(async () => ({ combat_revision: 5 }))
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 3, requestToken: 1,
    }))
    const missedEvent = {
      type: 'combat_update', event_id: 'combat-5', combat_revision: 5,
    }
    act(() => {
      result.current.dispatchEvent(missedEvent, {
        apply: event => appliedEvents.push(event.event_id),
        refresh,
      })
    })

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(appliedEvents).toEqual(['combat-5']))
    expect(result.current.syncStatus.combat.state).toBe('ready')
    expect(result.current.isDomainBlocked('combat')).toBe(false)

    act(() => {
      result.current.dispatchEvent(missedEvent, {
        apply: event => appliedEvents.push(event.event_id),
        refresh,
      })
    })
    expect(appliedEvents).toEqual(['combat-5'])
    expect(refresh).toHaveBeenCalledTimes(1)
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
    const apply = vi.fn()
    const { result } = renderHook(() => useRevisionedSync('session-1'))

    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'gap-5', combat_revision: 5 },
        { apply, refresh },
      )
    })

    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('error'))
    expect(result.current.isDomainBlocked('combat')).toBe(true)
    expect(apply).not.toHaveBeenCalled()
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

  it('rejects delayed snapshot tokens from an earlier session generation', () => {
    const applied = vi.fn()
    const { result, rerender } = renderHook(
      ({ sessionId }) => useRevisionedSync(sessionId),
      { initialProps: { sessionId: 'session-1' } },
    )
    let oldToken
    act(() => { oldToken = result.current.beginSnapshot('session') })

    rerender({ sessionId: 'session-2' })

    let newToken
    act(() => { newToken = result.current.beginSnapshot('session') })
    act(() => result.current.acceptSnapshot({
      domain: 'session', resource: 'session', revision: 2, requestToken: newToken,
    }))
    let delayed
    act(() => {
      delayed = result.current.acceptSnapshot({
        domain: 'session', resource: 'session', revision: 99, requestToken: oldToken,
      })
    })
    act(() => {
      result.current.dispatchEvent(
        { type: 'dm_responded', event_id: 'session-3', session_revision: 3 },
        { apply: applied },
      )
    })

    expect(delayed).toMatchObject({ accepted: false, reason: 'stale_generation' })
    expect(applied).toHaveBeenCalledTimes(1)
  })

  it('rejects a delayed equal-revision HTTP response in the active session', () => {
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    let olderToken
    let newerToken
    act(() => {
      olderToken = result.current.beginSnapshot('combat')
      newerToken = result.current.beginSnapshot('combat')
    })

    let newer
    act(() => {
      newer = result.current.acceptSnapshot({
        domain: 'combat', resource: 'combat', revision: 3, requestToken: newerToken,
      })
    })
    let delayed
    act(() => {
      delayed = result.current.acceptSnapshot({
        domain: 'combat', resource: 'combat', revision: 3, requestToken: olderToken,
      })
    })

    expect(newer).toMatchObject({ accepted: true, revision: 3 })
    expect(delayed).toMatchObject({ accepted: false, reason: 'superseded_request' })
    expect(result.current.syncStatus.combat.state).toBe('ready')
  })

  it('keeps host-transfer session authority live while combat recovery is blocked', async () => {
    const applied = []
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    act(() => {
      result.current.acceptSnapshot({
        domain: 'session', resource: 'room', revision: 4, requestToken: 1,
      })
      result.current.acceptSnapshot({
        domain: 'combat', resource: 'combat', revision: 3, requestToken: 1,
      })
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'combat-5', combat_revision: 5 },
        {
          apply: event => applied.push(event.event_id),
          refresh: vi.fn().mockRejectedValue(new Error('combat delivery gap')),
        },
      )
    })
    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('error'))

    act(() => {
      result.current.dispatchEvent(
        {
          type: 'host_transferred',
          event_id: 'host-transfer-5',
          session_revision: 5,
          new_host_user_id: 'user-2',
        },
        { apply: event => applied.push(event.event_id) },
      )
    })

    expect(applied).toEqual(['host-transfer-5'])
    expect(result.current.isDomainBlocked('session')).toBe(false)
    expect(result.current.isDomainBlocked('combat')).toBe(true)

    let reconnectToken
    act(() => { reconnectToken = result.current.beginSnapshot('combat') })
    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 5, requestToken: reconnectToken,
    }))

    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('ready'))
    expect(result.current.isDomainBlocked('combat')).toBe(false)
    expect(result.current.syncStatus.session.state).toBe('ready')
    expect(result.current.isDomainBlocked('session')).toBe(false)
    expect(applied).toEqual(['host-transfer-5', 'combat-5'])
  })

  it('unblocks an errored domain when normal events close the buffered gap', async () => {
    const applied = []
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'combat-3', combat_revision: 3 },
        { apply: event => applied.push(event.event_id), refresh: vi.fn().mockRejectedValue(new Error('offline')) },
      )
    })
    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('error'))

    act(() => {
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'combat-2', combat_revision: 2 },
        { apply: event => applied.push(event.event_id) },
      )
      result.current.dispatchEvent(
        { type: 'combat_update', event_id: 'combat-3', combat_revision: 3 },
        { apply: event => applied.push(event.event_id) },
      )
    })

    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('ready'))
    expect(result.current.isDomainBlocked('combat')).toBe(false)
    expect(applied).toEqual(['combat-2', 'combat-3'])
  })

  it('unblocks an errored domain after a successful reconnect snapshot', async () => {
    const applied = []
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    act(() => result.current.acceptSnapshot({
      domain: 'session', resource: 'session', revision: 1, requestToken: 1,
    }))
    act(() => {
      result.current.dispatchEvent(
        { type: 'dm_responded', event_id: 'session-3', session_revision: 3 },
        {
          apply: event => applied.push(event.event_id),
          refresh: vi.fn().mockRejectedValue(new Error('offline')),
        },
      )
    })
    await waitFor(() => expect(result.current.syncStatus.session.state).toBe('error'))

    let reconnectToken
    act(() => { reconnectToken = result.current.beginSnapshot('session') })
    act(() => result.current.acceptSnapshot({
      domain: 'session', resource: 'session', revision: 3, requestToken: reconnectToken,
    }))

    await waitFor(() => expect(result.current.syncStatus.session.state).toBe('ready'))
    expect(result.current.isDomainBlocked('session')).toBe(false)
    expect(applied).toEqual(['session-3'])

    act(() => {
      result.current.dispatchEvent(
        { type: 'dm_responded', event_id: 'session-3', session_revision: 3 },
        { apply: event => applied.push(event.event_id) },
      )
    })
    expect(applied).toEqual(['session-3'])
  })

  it('settles repeated canceled requests without accepting their delayed responses', () => {
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    const canceledTokens = []

    act(() => {
      for (let index = 0; index < 300; index += 1) {
        const token = result.current.beginSnapshot('session')
        canceledTokens.push(token)
        result.current.cancelSnapshot(token)
      }
    })

    let delayed
    act(() => {
      delayed = result.current.acceptSnapshot({
        domain: 'session',
        resource: 'session',
        revision: 99,
        requestToken: canceledTokens[0],
      })
    })
    expect(delayed).toMatchObject({ accepted: false })

    let freshToken
    act(() => { freshToken = result.current.beginSnapshot('session') })
    let fresh
    act(() => {
      fresh = result.current.acceptSnapshot({
        domain: 'session', resource: 'session', revision: 2, requestToken: freshToken,
      })
    })
    expect(fresh).toMatchObject({ accepted: true, revision: 2 })
  })

  it('unblocks an errored domain after a successful manual retry', async () => {
    const applied = []
    const { result } = renderHook(() => useRevisionedSync('session-1'))
    act(() => result.current.acceptSnapshot({
      domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
    }))
    const gapEvent = { type: 'combat_update', event_id: 'combat-3', combat_revision: 3 }
    act(() => {
      result.current.dispatchEvent(gapEvent, {
        apply: event => applied.push(event.event_id),
        refresh: vi.fn().mockRejectedValue(new Error('offline')),
      })
    })
    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('error'))

    const retry = vi.fn().mockResolvedValue({ combat_revision: 3 })
    act(() => {
      result.current.dispatchEvent(gapEvent, {
        apply: event => applied.push(event.event_id),
        refresh: retry,
      })
    })

    await waitFor(() => expect(retry).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(result.current.syncStatus.combat.state).toBe('ready'))
    expect(applied).toEqual(['combat-3'])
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
