import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { createRevisionOrdering } from '../utils/revisionOrdering'

const DOMAINS = ['session', 'combat']
const REVISION_FIELDS = {
  session: 'session_revision',
  combat: 'combat_revision',
}
const READY = { state: 'ready', message: '' }
const SYNCING = { state: 'syncing', message: '正在同步最新状态…' }
const SETTLED_TOKEN_LIMIT = 256

function initialStatus() {
  return {
    session: { ...READY },
    combat: { ...READY },
  }
}

function errorMessage(error) {
  return error instanceof Error && error.message
    ? error.message
    : '状态同步失败，请稍后重试。'
}

function rememberSettledToken(settledTokens, requestToken, reason) {
  settledTokens.set(requestToken, reason)
  while (settledTokens.size > SETTLED_TOKEN_LIMIT) {
    settledTokens.delete(settledTokens.keys().next().value)
  }
}

function findRevision(value, domain, visited = new Set()) {
  const revisionField = REVISION_FIELDS[domain]
  if (!revisionField || value === null || typeof value !== 'object') return null
  if (visited.has(value)) return null
  visited.add(value)

  const revisions = []
  const direct = value[revisionField]
  if (Number.isInteger(direct) && direct >= 0) revisions.push(direct)

  const nested = Array.isArray(value)
    ? value
    : [value[domain], value.session, value.combat, value.room]
  for (const candidate of nested) {
    const revision = findRevision(candidate, domain, visited)
    if (revision !== null) revisions.push(revision)
  }
  return revisions.length > 0 ? Math.max(...revisions) : null
}

export function useRevisionedSync(sessionId) {
  const orderingRef = useRef(createRevisionOrdering())
  const inflightRef = useRef({ session: null, combat: null })
  const generationRef = useRef(0)
  const requestSequenceRef = useRef(0)
  const requestRecordsRef = useRef(new Map())
  const settledTokensRef = useRef(new Map())
  const applyHandlersRef = useRef({ session: null, combat: null })
  const [syncStatus, setSyncStatus] = useState(initialStatus)

  useEffect(() => {
    const requestRecords = requestRecordsRef.current
    const settledTokens = settledTokensRef.current
    generationRef.current += 1
    orderingRef.current.reset()
    inflightRef.current = { session: null, combat: null }
    applyHandlersRef.current = { session: null, combat: null }
    setSyncStatus(initialStatus())

    return () => {
      generationRef.current += 1
      for (const requestToken of requestRecords.keys()) {
        rememberSettledToken(settledTokens, requestToken, 'stale_generation')
      }
      requestRecords.clear()
      applyHandlersRef.current = { session: null, combat: null }
    }
  }, [sessionId])

  const updateDomainStatus = useCallback((domain, nextStatus) => {
    if (!DOMAINS.includes(domain)) return
    setSyncStatus(previous => {
      const current = previous[domain]
      if (current.state === nextStatus.state && current.message === nextStatus.message) {
        return previous
      }
      return { ...previous, [domain]: nextStatus }
    })
  }, [])

  const beginSnapshot = useCallback(resource => {
    requestSequenceRef.current += 1
    const requestToken = requestSequenceRef.current
    requestRecordsRef.current.set(requestToken, {
      engineToken: orderingRef.current.beginRequest(resource),
      generation: generationRef.current,
      resource,
    })
    return requestToken
  }, [])

  const cancelSnapshot = useCallback((requestToken, reason = 'canceled_request') => {
    requestRecordsRef.current.delete(requestToken)
    if (
      Number.isInteger(requestToken)
      && requestToken > 0
      && requestToken <= requestSequenceRef.current
    ) {
      rememberSettledToken(settledTokensRef.current, requestToken, reason)
    }
  }, [])

  const prepareSnapshot = useCallback(snapshot => {
    const record = requestRecordsRef.current.get(snapshot?.requestToken)
    if (!record) {
      const knownReason = settledTokensRef.current.get(snapshot?.requestToken)
      const isCoordinatorToken = (
        Number.isInteger(snapshot?.requestToken)
        && snapshot.requestToken > 0
        && snapshot.requestToken <= requestSequenceRef.current
      )
      if (knownReason || isCoordinatorToken) {
        return {
          accepted: false,
          result: {
            accepted: false,
            domain: DOMAINS.includes(snapshot?.domain) ? snapshot.domain : null,
            reason: knownReason ?? 'settled_request',
          },
        }
      }
      return { accepted: true, snapshot }
    }
    if (
      record.generation !== generationRef.current
      || record.resource !== snapshot?.resource
    ) {
      return {
        accepted: false,
        result: {
          accepted: false,
          domain: DOMAINS.includes(snapshot?.domain) ? snapshot.domain : null,
          reason: 'stale_generation',
        },
      }
    }
    return {
      accepted: true,
      snapshot: { ...snapshot, requestToken: record.engineToken },
    }
  }, [])

  const settleAcceptedSnapshot = useCallback(domain => {
    if (!DOMAINS.includes(domain) || inflightRef.current[domain]) return
    const apply = applyHandlersRef.current[domain]
    if (typeof apply !== 'function') return
    const reconciled = orderingRef.current.reconcileBuffered(domain)
    for (const bufferedEvent of reconciled.apply) apply(bufferedEvent, { recovery: true })
    if (!orderingRef.current.hasBufferedAhead(domain)) {
      updateDomainStatus(domain, { ...READY })
    }
  }, [updateDomainStatus])

  const acceptSnapshot = useCallback(snapshot => {
    const prepared = prepareSnapshot(snapshot)
    cancelSnapshot(snapshot?.requestToken, 'settled_request')
    if (!prepared.accepted) return prepared.result

    const result = orderingRef.current.acceptSnapshot(prepared.snapshot)
    if (result.accepted) settleAcceptedSnapshot(result.domain)
    return result
  }, [cancelSnapshot, prepareSnapshot, settleAcceptedSnapshot])

  const acceptSnapshotBatch = useCallback(snapshots => {
    if (!Array.isArray(snapshots)) {
      return { accepted: false, results: [], reason: 'invalid_snapshot_batch' }
    }
    const prepared = snapshots.map(prepareSnapshot)
    for (const snapshot of snapshots) {
      cancelSnapshot(snapshot?.requestToken, 'settled_request')
    }
    if (prepared.some(item => !item.accepted)) {
      return {
        accepted: false,
        results: prepared.map(item => item.accepted
          ? { accepted: true, domain: item.snapshot?.domain, revision: item.snapshot?.revision ?? null }
          : item.result),
      }
    }

    const result = orderingRef.current.acceptSnapshotBatch(
      prepared.map(item => item.snapshot),
    )
    if (result.accepted) {
      for (const domain of new Set(result.results.map(item => item.domain))) {
        settleAcceptedSnapshot(domain)
      }
    }
    return result
  }, [cancelSnapshot, prepareSnapshot, settleAcceptedSnapshot])

  const dispatchEvent = useCallback((event, { apply, refresh } = {}) => {
    const classification = orderingRef.current.classifyEvent(event)
    if (DOMAINS.includes(classification.domain) && typeof apply === 'function') {
      applyHandlersRef.current[classification.domain] = apply
    }
    if (classification.kind === 'apply') {
      apply?.(event)
      if (DOMAINS.includes(classification.domain)) {
        const reconciled = orderingRef.current.reconcileBuffered(classification.domain)
        for (const bufferedEvent of reconciled.apply) apply?.(bufferedEvent, { recovery: true })
        if (
          !inflightRef.current[classification.domain]
          && !orderingRef.current.hasBufferedAhead(classification.domain)
        ) {
          updateDomainStatus(classification.domain, { ...READY })
        }
      }
      return classification
    }
    if (classification.kind === 'drop') return classification

    const { domain } = classification
    if (!DOMAINS.includes(domain)) return classification
    if (inflightRef.current[domain]) return inflightRef.current[domain]

    if (typeof refresh !== 'function') {
      updateDomainStatus(domain, {
        state: 'error',
        message: '缺少用于恢复最新状态的刷新操作。',
      })
      return classification
    }

    const generation = generationRef.current
    updateDomainStatus(domain, { ...SYNCING })

    const recover = async () => {
      let pendingRequestToken = null
      try {
        for (let attempt = 0; attempt < 2; attempt += 1) {
          const resource = `recovery:${domain}`
          const requestToken = beginSnapshot(resource)
          pendingRequestToken = requestToken
          const snapshot = await refresh()
          if (generation !== generationRef.current) {
            cancelSnapshot(requestToken, 'stale_generation')
            pendingRequestToken = null
            return { accepted: false, reason: 'session_changed' }
          }

          const revision = findRevision(snapshot, domain)
          if (revision !== null) {
            acceptSnapshot({
              domain,
              resource,
              revision,
              requestToken,
            })
          } else {
            cancelSnapshot(requestToken)
          }
          pendingRequestToken = null

          const reconciled = orderingRef.current.reconcileBuffered(domain)
          for (const bufferedEvent of reconciled.apply) apply?.(bufferedEvent, { recovery: true })

          if (!orderingRef.current.hasBufferedAhead(domain)) {
            updateDomainStatus(domain, { ...READY })
            return { accepted: true, domain }
          }
        }

        throw new Error('状态刷新后仍落后于实时事件。')
      } catch (error) {
        if (pendingRequestToken !== null) cancelSnapshot(pendingRequestToken)
        if (generation === generationRef.current) {
          updateDomainStatus(domain, { state: 'error', message: errorMessage(error) })
        }
        return { accepted: false, domain, error }
      }
    }

    const recoveryPromise = recover().finally(() => {
      if (inflightRef.current[domain] === recoveryPromise) {
        inflightRef.current[domain] = null
      }
    })
    inflightRef.current[domain] = recoveryPromise
    return recoveryPromise
  }, [acceptSnapshot, beginSnapshot, cancelSnapshot, updateDomainStatus])

  const isDomainBlocked = useCallback(domain => (
    DOMAINS.includes(domain) && syncStatus[domain].state !== 'ready'
  ), [syncStatus])

  const currentRevision = useCallback(domain => orderingRef.current.currentRevision(domain), [])

  return useMemo(() => ({
    currentRevision,
    beginSnapshot,
    cancelSnapshot,
    acceptSnapshot,
    acceptSnapshotBatch,
    dispatchEvent,
    syncStatus,
    isDomainBlocked,
  }), [
    acceptSnapshot,
    acceptSnapshotBatch,
    beginSnapshot,
    cancelSnapshot,
    currentRevision,
    dispatchEvent,
    isDomainBlocked,
    syncStatus,
  ])
}
