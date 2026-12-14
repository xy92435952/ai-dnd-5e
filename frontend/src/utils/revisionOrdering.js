const SESSION_EVENT_TYPES = new Set([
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
  'gameplay_updated',
  'check_pending_ceremony',
  'dice_roll_ceremony',
])

const COMBAT_EVENT_TYPES = new Set([
  'combat_update',
  'turn_changed',
  'entity_moved',
])

const DOMAINS = ['session', 'combat']
const REVISION_FIELDS = {
  session: 'session_revision',
  combat: 'combat_revision',
}

function isDomain(domain) {
  return DOMAINS.includes(domain)
}

function isRevision(revision) {
  return Number.isInteger(revision) && revision >= 0
}

function boundedLimit(value, fallback) {
  return Number.isFinite(value) ? Math.max(0, Math.floor(value)) : fallback
}

function eventId(event) {
  return typeof event?.event_id === 'string' && event.event_id.length > 0
    ? event.event_id
    : null
}

export function eventRevisionDomain(event) {
  if (SESSION_EVENT_TYPES.has(event?.type)) return 'session'
  if (COMBAT_EVENT_TYPES.has(event?.type)) return 'combat'
  return null
}

export function createRevisionOrdering({
  seenLimit = 256,
  bufferLimit = 32,
} = {}) {
  const maximumSeen = boundedLimit(seenLimit, 256)
  const maximumBuffered = boundedLimit(bufferLimit, 32)
  const revisions = { session: null, combat: null }
  const seenIds = { session: new Map(), combat: new Map() }
  const buffers = { session: [], combat: [] }
  const bufferSequence = { session: 0, combat: 0 }
  const requestTokens = new Map()

  function reset() {
    for (const domain of DOMAINS) {
      revisions[domain] = null
      seenIds[domain].clear()
      buffers[domain] = []
      bufferSequence[domain] = 0
    }
    requestTokens.clear()
  }

  function beginRequest(resource) {
    const token = (requestTokens.get(resource) ?? 0) + 1
    requestTokens.set(resource, token)
    return token
  }

  function acceptSnapshotAgainst(
    { domain, revision, resource, requestToken } = {},
    targetRevisions,
    targetRequestTokens,
  ) {
    if (
      !isDomain(domain)
      || !Number.isInteger(requestToken)
      || requestToken < 0
    ) {
      return { accepted: false, domain: isDomain(domain) ? domain : null, reason: 'invalid_snapshot' }
    }

    const latestRequestToken = targetRequestTokens.get(resource) ?? 0
    if (requestToken > latestRequestToken) {
      targetRequestTokens.set(resource, requestToken)
    }

    const current = targetRevisions[domain]
    if (revision === undefined || revision === null) {
      if (current !== null) {
        return { accepted: false, domain, reason: 'unversioned_after_baseline' }
      }
      if (requestToken < latestRequestToken) {
        return { accepted: false, domain, reason: 'superseded_request' }
      }
      return { accepted: true, domain, revision: null }
    }
    if (!isRevision(revision)) {
      return { accepted: false, domain, reason: 'invalid_snapshot' }
    }
    if (current !== null && revision < current) {
      return { accepted: false, domain, reason: 'stale_revision' }
    }
    if (current === revision && requestToken < latestRequestToken) {
      return { accepted: false, domain, reason: 'superseded_request' }
    }

    if (current === null || revision > current) {
      targetRevisions[domain] = revision
    }
    return { accepted: true, domain, revision }
  }

  function acceptSnapshot(snapshot) {
    return acceptSnapshotAgainst(snapshot, revisions, requestTokens)
  }

  function acceptSnapshotBatch(snapshots) {
    if (!Array.isArray(snapshots)) {
      return { accepted: false, results: [], reason: 'invalid_snapshot_batch' }
    }

    const stagedRevisions = { ...revisions }
    const stagedRequestTokens = new Map(requestTokens)
    const results = snapshots.map(snapshot => acceptSnapshotAgainst(
      snapshot,
      stagedRevisions,
      stagedRequestTokens,
    ))
    const accepted = results.every(result => result.accepted)
    if (accepted) {
      for (const domain of DOMAINS) revisions[domain] = stagedRevisions[domain]
      requestTokens.clear()
      for (const [resource, token] of stagedRequestTokens) {
        requestTokens.set(resource, token)
      }
    }
    return { accepted, results }
  }

  function rememberSeen(domain, event) {
    const id = eventId(event)
    if (id === null || maximumSeen === 0) return

    seenIds[domain].set(id, true)
    while (seenIds[domain].size > maximumSeen) {
      seenIds[domain].delete(seenIds[domain].keys().next().value)
    }
  }

  function bufferEvent(domain, event) {
    if (maximumBuffered === 0) return

    const id = eventId(event)
    if (
      id !== null
      && buffers[domain].some(entry => eventId(entry.event) === id)
    ) {
      return
    }

    buffers[domain].push({
      event: { ...event },
      sequence: bufferSequence[domain],
    })
    bufferSequence[domain] += 1
    if (buffers[domain].length > maximumBuffered) {
      const revisionField = REVISION_FIELDS[domain]
      buffers[domain] = buffers[domain]
        .sort((left, right) => (
          right.event[revisionField] - left.event[revisionField]
          || right.sequence - left.sequence
        ))
        .slice(0, maximumBuffered)
        .sort((left, right) => left.sequence - right.sequence)
    }
  }

  function classifyEvent(event) {
    const domain = eventRevisionDomain(event)
    if (domain === null) {
      return { kind: 'apply', domain: null, revision: null }
    }

    const revision = event?.[REVISION_FIELDS[domain]]
    const current = revisions[domain]
    if (!isRevision(revision)) {
      if (current === null) {
        return { kind: 'apply', domain, revision: null }
      }
      return { kind: 'refresh', domain, reason: 'unversioned_after_baseline' }
    }

    if (current === null) {
      revisions[domain] = revision
      rememberSeen(domain, event)
      return { kind: 'apply', domain, revision }
    }
    if (revision < current) {
      return { kind: 'drop', domain, reason: 'stale_revision' }
    }
    if (revision === current) {
      const id = eventId(event)
      if (id !== null && seenIds[domain].has(id)) {
        return { kind: 'drop', domain, reason: 'duplicate_event' }
      }
      rememberSeen(domain, event)
      return { kind: 'apply', domain, revision }
    }
    if (revision === current + 1) {
      revisions[domain] = revision
      rememberSeen(domain, event)
      return { kind: 'apply', domain, revision }
    }

    bufferEvent(domain, event)
    return { kind: 'refresh', domain, reason: 'revision_gap' }
  }

  function reconcileBuffered(domain) {
    if (!isDomain(domain) || revisions[domain] === null) {
      return { apply: [] }
    }

    const current = revisions[domain]
    const apply = []
    const retained = []
    for (const entry of buffers[domain]) {
      const event = entry.event
      const revision = event[REVISION_FIELDS[domain]]
      if (revision < current) continue
      if (revision > current) {
        retained.push(entry)
        continue
      }

      const id = eventId(event)
      if (id !== null && seenIds[domain].has(id)) continue
      rememberSeen(domain, event)
      apply.push({ ...event })
    }
    buffers[domain] = retained
    return { apply }
  }

  function currentRevision(domain) {
    return isDomain(domain) ? revisions[domain] : null
  }

  function hasBufferedAhead(domain) {
    if (!isDomain(domain) || revisions[domain] === null) return false
    const current = revisions[domain]
    return buffers[domain].some(
      entry => entry.event[REVISION_FIELDS[domain]] > current,
    )
  }

  return {
    reset,
    beginRequest,
    acceptSnapshot,
    acceptSnapshotBatch,
    classifyEvent,
    reconcileBuffered,
    currentRevision,
    hasBufferedAhead,
  }
}
