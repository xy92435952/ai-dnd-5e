import { useCallback, useEffect, useRef, useState } from 'react'
import { gameApi } from '../api/client'
import { applyCombatSessionSnapshot } from '../utils/combatSession'
import { isCombatEndedError } from '../utils/combatEnded'
import { getAuthToken } from './useAuthToken'

const inFlightCombatSnapshots = new Map()

function acquireCombatSnapshot(sessionId, token, fresh) {
  // A command confirmation starts after its POST. A new credential gets its own reads.
  let entry = fresh ? null : inFlightCombatSnapshots.get(sessionId)
  if (!entry || entry.token !== token) {
    entry = { token, consumers: 0, promise: null }
    entry.promise = (async () => {
      try {
        let combat
        try { combat = await gameApi.getCombat(sessionId) }
        catch (error) {
          if (!isCombatEndedError(error)) throw error
          combat = null
        }
        if (token !== getAuthToken()) return null
        const session = await gameApi.getSession(sessionId)
        if (combat && session.combat_active === false) combat = null
        if (!combat && session.combat_active === true) throw new Error('战斗状态正在更新，正在重新同步。')
        return { combat, session }
      } finally {
        if (inFlightCombatSnapshots.get(sessionId) === entry) {
          inFlightCombatSnapshots.delete(sessionId)
        }
      }
    })()
    inFlightCombatSnapshots.set(sessionId, entry)
  }

  entry.consumers += 1
  let released = false
  return {
    promise: entry.promise,
    release() {
      if (released) return
      released = true
      entry.consumers -= 1
      if (entry.consumers !== 0) return

      // StrictMode immediately re-runs the effect after cleanup. Defer expiry by
      // one microtask so that live mount can acquire the same in-flight request.
      Promise.resolve().then(() => {
        if (
          entry.consumers === 0
          && inFlightCombatSnapshots.get(sessionId) === entry
        ) {
          inFlightCombatSnapshots.delete(sessionId)
        }
      })
    },
  }
}

export function useCombatLoader({
  sessionId,
  initiativeShown,
  aiTimer,
  setCombat,
  setSession,
  setPlayerId,
  setPlayerSpellSlots,
  setPlayerKnownSpells,
  setPlayerCantrips,
  setPlayerClass,
  setPlayerLevel,
  setClassResources,
  setPlayerSubclass,
  setPlayerSubclassEffects,
  setTurnState,
  setReactionPrompt,
  setSmitePrompt,
  setLairActionPrompt,
  setLegendaryActionPrompt,
  setLogs,
  setInitiativeShown,
  setError,
  onCombatEnded,
  showDice,
  triggerAiTurn,
  isPlayerTurn,
  canDriveAiTurns = true,
  revisionSync,
  isSyncBlocked = () => false,
  canDriveAiTurnsNow = () => canDriveAiTurns,
}) {
  // The protected route remounts when the credential and profile agree.
  const [token] = useState(getAuthToken)
  const beginSnapshot = revisionSync?.beginSnapshot
  const cancelSnapshot = revisionSync?.cancelSnapshot
  const acceptSnapshot = revisionSync?.acceptSnapshot
  const acceptSnapshotBatch = revisionSync?.acceptSnapshotBatch
  const lifecycleRef = useRef(0)
  const retryTimerRef = useRef(null)
  const retryCountRef = useRef(0)
  const snapshotErrorRef = useRef(null)
  const activeRequestReleasesRef = useRef(new Set())

  const loadSessionSnapshot = useCallback(async ({ throwOnError = false } = {}) => {
    if (token !== getAuthToken()) return null
    const lifecycle = lifecycleRef.current
    const resource = 'post-combat-session'
    const requestToken = beginSnapshot?.(resource)
    try {
      const data = await gameApi.getSession(sessionId)
      if (lifecycle !== lifecycleRef.current || token !== getAuthToken()) {
        cancelSnapshot?.(requestToken)
        return null
      }
      const accepted = acceptSnapshot?.({
        domain: 'session',
        resource,
        revision: data?.session_revision,
        requestToken,
      }) ?? { accepted: true }
      if (!accepted.accepted) return null
      setSession(data)
      return data
    } catch (error) {
      cancelSnapshot?.(requestToken)
      if (throwOnError && lifecycle === lifecycleRef.current && token === getAuthToken()) throw error
      return null
    }
  }, [acceptSnapshot, beginSnapshot, cancelSnapshot, sessionId, setSession, token])

  const loadCombat = useCallback(async ({
    throwOnError = false,
    scheduleAi = true,
    fresh = false,
    snapshotRetry = 0,
  } = {}) => {
    if (token !== getAuthToken()) return null
    const lifecycle = lifecycleRef.current
    const combatToken = beginSnapshot?.('combat')
    const sessionToken = beginSnapshot?.('session')
    const request = acquireCombatSnapshot(sessionId, token, fresh)
    activeRequestReleasesRef.current.add(request.release)
    try {
      const snapshot = await request.promise
      if (!snapshot || lifecycle !== lifecycleRef.current || token !== getAuthToken()) {
        cancelSnapshot?.(combatToken)
        cancelSnapshot?.(sessionToken)
        return null
      }
      const { combat: data, session: sessionData } = snapshot
      const accepted = acceptSnapshotBatch?.([
        {
          domain: 'combat',
          resource: 'combat',
          revision: data?.combat_revision ?? sessionData.combat_revision,
          requestToken: combatToken,
        },
        {
          domain: 'session',
          resource: 'session',
          revision: sessionData.session_revision,
          requestToken: sessionToken,
        },
      ]) ?? { accepted: true }
      if (!accepted.accepted) {
        // A WS refresh may supersede the command's confirmation fetch. Obtain
        // another gated snapshot; never treat rejected data as confirmation or
        // replay the mutation. Bound retries if the room keeps changing.
        const rejected = (accepted.results || [accepted]).filter(item => !item.accepted)
        if (throwOnError && snapshotRetry < 2 && rejected.length
            && rejected.every(item => ['superseded_request', 'stale_revision'].includes(item.reason))) {
          return latestLoadCombatRef.current({ throwOnError, scheduleAi, fresh, snapshotRetry: snapshotRetry + 1 })
        }
        return null
      }

      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
      retryCountRef.current = 0
      const previousError = snapshotErrorRef.current
      if (previousError) {
        // A snapshot may clear its own connection notice, never a newer action
        // failure whose original request still needs the player's confirmation.
        setError(current => current === previousError ? '' : current)
        snapshotErrorRef.current = null
      }
      if (!data) {
        setSession(sessionData)
        if (aiTimer.current) clearTimeout(aiTimer.current)
        aiTimer.current = null
        onCombatEnded?.(sessionData.game_state?.last_encounter_result?.outcome || 'ended')
        return { combat: null, combatEnded: true }
      }
      const {
        playerId: pid,
        playerEntry,
        pendingReaction,
        lairActionPrompt,
        legendaryActionPrompt,
      } = applyCombatSessionSnapshot({
        combatData: data,
        sessionData,
        setCombat,
        setSession,
        setPlayerId,
        setPlayerSpellSlots,
        setPlayerKnownSpells,
        setPlayerCantrips,
        setPlayerClass,
        setPlayerLevel,
        setClassResources,
        setPlayerSubclass,
        setPlayerSubclassEffects,
        setTurnState,
        setReactionPrompt,
        setSmitePrompt,
        setLairActionPrompt,
        setLegendaryActionPrompt,
        setLogs,
      })

      if (data.round_number === 1 && !initiativeShown && pid) {
        if (playerEntry && playerEntry.initiative != null) {
          setInitiativeShown(true)
          const d20Val = playerEntry.d20 || playerEntry.initiative
          // Initiative has already been settled by the backend; avoid opening an interactive roll prompt on load.
          showDice({ faces: 20, result: d20Val, label: '先攻检定' })
        }
      }

      if (aiTimer.current) {
        clearTimeout(aiTimer.current)
        aiTimer.current = null
      }

      const pendingBossPrompt = lairActionPrompt || legendaryActionPrompt
      if (
        scheduleAi
        && canDriveAiTurnsNow()
        && !isSyncBlocked()
        && !data.reaction_pending
        && !Object.values(data.turn_states || {}).some(state => state.pending_attack?.hit || state.pending_spell || (state.pending_smite && !state.pending_smite.used))
        && !pendingReaction
        && !pendingBossPrompt
        && !isPlayerTurn(data)
      ) {
        aiTimer.current = setTimeout(() => {
          aiTimer.current = null
          if (token === getAuthToken() && !isSyncBlocked() && canDriveAiTurnsNow()) triggerAiTurn()
        }, 1000)
      }
      return { combat: data, session: sessionData }
    } catch (e) {
      cancelSnapshot?.(combatToken)
      cancelSnapshot?.(sessionToken)
      if (lifecycle !== lifecycleRef.current || token !== getAuthToken()) return null
      if (isCombatEndedError(e)) {
        clearTimeout(retryTimerRef.current)
        retryTimerRef.current = null
        if (aiTimer.current) {
          clearTimeout(aiTimer.current)
          aiTimer.current = null
        }
        onCombatEnded?.()
        return { combat: null, combatEnded: true }
      }
      const status = e?.status ?? e?.response?.status
      const retryable = !status || status >= 500 || status === 408 || status === 429
      if (retryable) {
        clearTimeout(retryTimerRef.current)
        const delay = Math.min(3000 * 2 ** retryCountRef.current++, 30000)
        retryTimerRef.current = setTimeout(() => latestLoadCombatRef.current({ scheduleAi: false }), delay)
      }
      const message = retryable
        ? '暂时无法同步战场。正在自动重试，也可以点击“重新连接”。'
        : e.message
      snapshotErrorRef.current = message
      setError(message)
      if (throwOnError) throw e
      return null
    } finally {
      activeRequestReleasesRef.current.delete(request.release)
      request.release()
    }
  }, [
    acceptSnapshotBatch,
    aiTimer,
    beginSnapshot,
    cancelSnapshot,
    canDriveAiTurnsNow,
    initiativeShown,
    isSyncBlocked,
    isPlayerTurn,
    sessionId,
    setClassResources,
    setCombat,
    setError,
    setInitiativeShown,
    setLogs,
    setPlayerCantrips,
    setPlayerClass,
    setPlayerId,
    setPlayerKnownSpells,
    setPlayerLevel,
    setPlayerSpellSlots,
    setPlayerSubclass,
    setPlayerSubclassEffects,
    setReactionPrompt,
    setSmitePrompt,
    setLairActionPrompt,
    setLegendaryActionPrompt,
    setSession,
    setTurnState,
    onCombatEnded,
    showDice,
    token,
    triggerAiTurn,
  ])

  useEffect(() => () => {
    lifecycleRef.current += 1
    clearTimeout(retryTimerRef.current)
    retryCountRef.current = 0
    snapshotErrorRef.current = null
    for (const release of activeRequestReleasesRef.current) release()
    activeRequestReleasesRef.current.clear()
  }, [sessionId])

  const latestLoadCombatRef = useRef(loadCombat)
  latestLoadCombatRef.current = loadCombat

  useEffect(() => {
    const resume = () => {
      if (!retryTimerRef.current) return
      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
      void latestLoadCombatRef.current({ scheduleAi: false })
    }
    window.addEventListener('online', resume)
    return () => window.removeEventListener('online', resume)
  }, [])

  useEffect(() => {
    latestLoadCombatRef.current()
    return () => {
      clearTimeout(aiTimer.current)
      aiTimer.current = null
    }
  }, [sessionId, aiTimer])

  return { loadCombat, loadSessionSnapshot }
}
