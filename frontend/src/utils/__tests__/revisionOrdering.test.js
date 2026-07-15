import { describe, expect, it } from 'vitest'

import { createRevisionOrdering, eventRevisionDomain } from '../revisionOrdering'

const SESSION_TYPES = [
  'member_joined',
  'member_left',
  'member_kicked',
  'member_online',
  'member_offline',
  'host_transferred',
  'character_claimed',
  'game_started',
  'ai_companions_filled',
  'dm_thinking_start',
  'dm_responded',
  'dm_speak_turn',
  'room_state_updated',
  'exploration_reaction_prompt',
]

const COMBAT_TYPES = ['combat_update', 'turn_changed', 'entity_moved']

describe('eventRevisionDomain', () => {
  it.each(SESSION_TYPES)('maps %s to the session domain', (type) => {
    expect(eventRevisionDomain({ type })).toBe('session')
  })

  it.each(COMBAT_TYPES)('maps %s to the combat domain', (type) => {
    expect(eventRevisionDomain({ type })).toBe('combat')
  })

  it.each(['room_dissolved', 'typing', 'error', 'ping', 'pong', 'future_event'])(
    'keeps transport and unknown event %s outside revision domains',
    (type) => {
      expect(eventRevisionDomain({
        type,
        session_revision: 99,
        combat_revision: 99,
      })).toBeNull()
    },
  )

  it('maps malformed input to no revision domain', () => {
    expect(eventRevisionDomain(null)).toBeNull()
    expect(eventRevisionDomain({})).toBeNull()
  })
})

describe('createRevisionOrdering event classification', () => {
  it('drops stale and duplicate events but accepts distinct events at one revision', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'session',
      revision: 4,
      resource: 'room',
      requestToken: 1,
    })

    expect(ordering.classifyEvent({
      type: 'room_state_updated',
      event_id: 'old',
      session_revision: 3,
    }).kind).toBe('drop')
    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'a',
      session_revision: 4,
    }).kind).toBe('apply')
    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'a',
      session_revision: 4,
    }).kind).toBe('drop')
    expect(ordering.classifyEvent({
      type: 'room_state_updated',
      event_id: 'b',
      session_revision: 4,
    }).kind).toBe('apply')
  })

  it('advances exactly one revision and keeps session and combat baselines independent', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'session',
      revision: 7,
      resource: 'room',
      requestToken: 1,
    })
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 2,
      resource: 'combat',
      requestToken: 1,
    })

    expect(ordering.classifyEvent({
      type: 'combat_update',
      event_id: 'combat-3',
      combat_revision: 3,
    })).toEqual({ kind: 'apply', domain: 'combat', revision: 3 })
    expect(ordering.currentRevision('combat')).toBe(3)
    expect(ordering.currentRevision('session')).toBe(7)
  })

  it('uses the first versioned event as the domain baseline', () => {
    const ordering = createRevisionOrdering()

    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'initial-12',
      session_revision: 12,
    })).toEqual({ kind: 'apply', domain: 'session', revision: 12 })
    expect(ordering.currentRevision('session')).toBe(12)
    expect(ordering.classifyEvent({
      type: 'room_state_updated',
      event_id: 'stale-11',
      session_revision: 11,
    }).kind).toBe('drop')
  })

  it('accepts known unversioned state events only before a versioned baseline', () => {
    const ordering = createRevisionOrdering()

    expect(ordering.classifyEvent({
      type: 'member_joined',
      event_id: 'legacy-before',
    })).toEqual({ kind: 'apply', domain: 'session', revision: null })
    expect(ordering.currentRevision('session')).toBeNull()

    ordering.classifyEvent({
      type: 'room_state_updated',
      event_id: 'baseline',
      session_revision: 6,
    })

    const legacyAfter = ordering.classifyEvent({
      type: 'member_left',
      event_id: 'legacy-after',
    })
    expect(legacyAfter.kind).toBe('refresh')
    expect(legacyAfter.domain).toBe('session')
    expect(ordering.currentRevision('session')).toBe(6)
    expect(ordering.hasBufferedAhead('session')).toBe(false)
  })

  it('passes transport and unknown events through without changing a baseline', () => {
    const ordering = createRevisionOrdering()

    expect(ordering.classifyEvent({
      type: 'typing',
      session_revision: 20,
    })).toEqual({ kind: 'apply', domain: null, revision: null })
    expect(ordering.classifyEvent({
      type: 'future_event',
      combat_revision: 20,
    })).toEqual({ kind: 'apply', domain: null, revision: null })
    expect(ordering.currentRevision('session')).toBeNull()
    expect(ordering.currentRevision('combat')).toBeNull()
  })
})

describe('createRevisionOrdering gap buffering', () => {
  it('buffers a gap and reconciles only events at the fetched revision', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 2,
      resource: 'combat',
      requestToken: 1,
    })

    expect(ordering.classifyEvent({
      type: 'combat_update',
      event_id: 'c5',
      combat_revision: 5,
    }).kind).toBe('refresh')
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 5,
      resource: 'combat',
      requestToken: 2,
    })
    expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual(['c5'])
  })

  it('discards lower buffered events, applies distinct exact events once, and retains ahead events', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 1,
      resource: 'combat',
      requestToken: 1,
    })

    for (const [eventId, revision] of [
      ['c4', 4],
      ['c5-a', 5],
      ['c5-a', 5],
      ['c5-b', 5],
      ['c7', 7],
    ]) {
      ordering.classifyEvent({
        type: 'combat_update',
        event_id: eventId,
        combat_revision: revision,
      })
    }

    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 5,
      resource: 'combat',
      requestToken: 2,
    })
    expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual([
      'c5-a',
      'c5-b',
    ])
    expect(ordering.hasBufferedAhead('combat')).toBe(true)
    expect(ordering.reconcileBuffered('combat').apply).toEqual([])

    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 7,
      resource: 'combat',
      requestToken: 3,
    })
    expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual(['c7'])
    expect(ordering.hasBufferedAhead('combat')).toBe(false)
  })

  it('caps the buffer by highest revision and stores mutation-safe event copies', () => {
    const ordering = createRevisionOrdering({ bufferLimit: 2 })
    ordering.acceptSnapshot({
      domain: 'session',
      revision: 1,
      resource: 'room',
      requestToken: 1,
    })
    const retainedEvent = {
      type: 'dm_responded',
      event_id: 'revision-4',
      session_revision: 4,
    }

    ordering.classifyEvent(retainedEvent)
    ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'evicted-revision-3',
      session_revision: 3,
    })
    ordering.classifyEvent({
      type: 'room_state_updated',
      event_id: 'revision-5',
      session_revision: 5,
    })
    retainedEvent.event_id = 'mutated'
    retainedEvent.session_revision = 99

    ordering.acceptSnapshot({
      domain: 'session',
      revision: 3,
      resource: 'room',
      requestToken: 2,
    })
    expect(ordering.reconcileBuffered('session').apply.map(event => event.event_id)).toEqual([
    ])
    expect(ordering.hasBufferedAhead('session')).toBe(true)

    ordering.acceptSnapshot({
      domain: 'session',
      revision: 4,
      resource: 'room',
      requestToken: 3,
    })
    expect(ordering.reconcileBuffered('session').apply.map(event => event.event_id)).toEqual([
      'revision-4',
    ])
    expect(ordering.hasBufferedAhead('session')).toBe(true)

    ordering.acceptSnapshot({
      domain: 'session',
      revision: 5,
      resource: 'room',
      requestToken: 4,
    })
    expect(ordering.reconcileBuffered('session').apply.map(event => event.event_id)).toEqual([
      'revision-5',
    ])
  })

  it('retains the highest buffered revisions when a lower revision arrives late', () => {
    const ordering = createRevisionOrdering({ bufferLimit: 2 })
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 1,
      resource: 'combat',
      requestToken: 1,
    })

    for (const [eventId, revision] of [
      ['combat-100', 100],
      ['combat-101', 101],
      ['late-combat-3', 3],
    ]) {
      ordering.classifyEvent({
        type: 'combat_update',
        event_id: eventId,
        combat_revision: revision,
      })
    }

    ordering.acceptSnapshot({
      domain: 'combat', revision: 3, resource: 'combat', requestToken: 2,
    })
    expect(ordering.reconcileBuffered('combat').apply).toEqual([])
    ordering.acceptSnapshot({
      domain: 'combat', revision: 100, resource: 'combat', requestToken: 3,
    })
    expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual([
      'combat-100',
    ])
    ordering.acceptSnapshot({
      domain: 'combat', revision: 101, resource: 'combat', requestToken: 4,
    })
    expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual([
      'combat-101',
    ])
  })

  it('retains newest distinct events deterministically at the same high revision', () => {
    const ordering = createRevisionOrdering({ bufferLimit: 2 })
    ordering.acceptSnapshot({
      domain: 'session', revision: 1, resource: 'room', requestToken: 1,
    })

    for (const eventId of ['revision-5-a', 'revision-5-b', 'revision-5-c', 'revision-5-c']) {
      ordering.classifyEvent({
        type: 'dm_responded',
        event_id: eventId,
        session_revision: 5,
      })
    }

    ordering.acceptSnapshot({
      domain: 'session', revision: 5, resource: 'room', requestToken: 2,
    })
    expect(ordering.reconcileBuffered('session').apply.map(event => event.event_id)).toEqual([
      'revision-5-b',
      'revision-5-c',
    ])
    expect(ordering.reconcileBuffered('session').apply).toEqual([])
  })
})

describe('createRevisionOrdering snapshots and bounds', () => {
  it('accepts legacy snapshots only before a versioned baseline exists', () => {
    const ordering = createRevisionOrdering()

    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: undefined,
      resource: 'session',
      requestToken: ordering.beginRequest('session'),
    })).toMatchObject({ accepted: true, domain: 'session', revision: null })
    expect(ordering.currentRevision('session')).toBeNull()

    ordering.acceptSnapshot({
      domain: 'session',
      revision: 5,
      resource: 'session',
      requestToken: ordering.beginRequest('session'),
    })
    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: undefined,
      resource: 'session',
      requestToken: ordering.beginRequest('session'),
    })).toMatchObject({ accepted: false, reason: 'unversioned_after_baseline' })
    expect(ordering.currentRevision('session')).toBe(5)
  })

  it('rejects an entire snapshot batch without mutating an earlier accepted domain', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'combat', revision: 2, resource: 'combat', requestToken: 1,
    })
    ordering.acceptSnapshot({
      domain: 'session', revision: 5, resource: 'session', requestToken: 1,
    })

    const result = ordering.acceptSnapshotBatch([
      { domain: 'combat', revision: 3, resource: 'combat', requestToken: 2 },
      { domain: 'session', revision: 4, resource: 'session', requestToken: 2 },
    ])

    expect(result.accepted).toBe(false)
    expect(result.results.map(item => item.accepted)).toEqual([true, false])
    expect(ordering.currentRevision('combat')).toBe(2)
    expect(ordering.currentRevision('session')).toBe(5)
    expect(ordering.beginRequest('combat')).toBe(2)
  })

  it('rejects an older equal-revision request token', () => {
    const ordering = createRevisionOrdering()
    const first = ordering.beginRequest('room')
    const second = ordering.beginRequest('room')

    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: 3,
      resource: 'room',
      requestToken: second,
    }).accepted).toBe(true)
    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: 3,
      resource: 'room',
      requestToken: first,
    }).accepted).toBe(false)
  })

  it('rejects stale snapshots but lets a newer revision advance despite an older token', () => {
    const ordering = createRevisionOrdering()
    const first = ordering.beginRequest('room')
    const second = ordering.beginRequest('room')

    ordering.acceptSnapshot({
      domain: 'session',
      revision: 5,
      resource: 'room',
      requestToken: second,
    })
    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: 4,
      resource: 'room',
      requestToken: second,
    }).accepted).toBe(false)
    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: 6,
      resource: 'room',
      requestToken: first,
    }).accepted).toBe(true)
    expect(ordering.currentRevision('session')).toBe(6)
    expect(ordering.acceptSnapshot({
      domain: 'session',
      revision: 5,
      resource: 'room',
      requestToken: ordering.beginRequest('room'),
    }).accepted).toBe(false)
    expect(ordering.currentRevision('session')).toBe(6)
  })

  it('caps seen IDs by insertion order', () => {
    const ordering = createRevisionOrdering({ seenLimit: 2 })
    ordering.acceptSnapshot({
      domain: 'session',
      revision: 4,
      resource: 'room',
      requestToken: 1,
    })

    for (const eventId of ['a', 'b', 'c']) {
      expect(ordering.classifyEvent({
        type: 'dm_responded',
        event_id: eventId,
        session_revision: 4,
      }).kind).toBe('apply')
    }
    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'c',
      session_revision: 4,
    }).kind).toBe('drop')
    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'a',
      session_revision: 4,
    }).kind).toBe('apply')
  })

  it('uses the default 256-entry seen-ID limit', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'session',
      revision: 4,
      resource: 'room',
      requestToken: 1,
    })

    for (let index = 0; index <= 256; index += 1) {
      ordering.classifyEvent({
        type: 'dm_responded',
        event_id: `event-${index}`,
        session_revision: 4,
      })
    }

    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'event-256',
      session_revision: 4,
    }).kind).toBe('drop')
    expect(ordering.classifyEvent({
      type: 'dm_responded',
      event_id: 'event-0',
      session_revision: 4,
    }).kind).toBe('apply')
  })

  it('uses the default 32-entry newest-insertion buffer limit', () => {
    const ordering = createRevisionOrdering()
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 0,
      resource: 'combat',
      requestToken: 1,
    })

    for (let revision = 2; revision <= 34; revision += 1) {
      ordering.classifyEvent({
        type: 'combat_update',
        event_id: `combat-${revision}`,
        combat_revision: revision,
      })
    }

    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 2,
      resource: 'combat',
      requestToken: 2,
    })
    expect(ordering.reconcileBuffered('combat').apply).toEqual([])
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 3,
      resource: 'combat',
      requestToken: 3,
    })
    expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual([
      'combat-3',
    ])
  })

  it('reset clears revisions, buffers, seen IDs, and request counters', () => {
    const ordering = createRevisionOrdering()
    ordering.beginRequest('room')
    ordering.acceptSnapshot({
      domain: 'combat',
      revision: 1,
      resource: 'combat',
      requestToken: 1,
    })
    ordering.classifyEvent({
      type: 'combat_update',
      event_id: 'ahead',
      combat_revision: 3,
    })

    ordering.reset()

    expect(ordering.currentRevision('combat')).toBeNull()
    expect(ordering.hasBufferedAhead('combat')).toBe(false)
    expect(ordering.beginRequest('room')).toBe(1)
    expect(ordering.classifyEvent({
      type: 'combat_update',
      event_id: 'ahead',
      combat_revision: 3,
    }).kind).toBe('apply')
  })
})
