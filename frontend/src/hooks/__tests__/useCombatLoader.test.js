import { StrictMode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { getCombatMock, getSessionMock } = vi.hoisted(() => ({
  getCombatMock: vi.fn(),
  getSessionMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    getCombat: getCombatMock,
    getSession: getSessionMock,
  },
}))

import { useCombatLoader } from '../useCombatLoader'

function deferred() {
  let resolve
  const promise = new Promise(resolvePromise => { resolve = resolvePromise })
  return { promise, resolve }
}

describe('useCombatLoader', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
  })

  afterEach(() => { localStorage.removeItem('token') })

  function renderLoader(overrides = {}) {
    const aiTimer = { current: null }
    const deps = {
      sessionId: 'sess-1',
      initiativeShown: false,
      aiTimer,
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLairActionPrompt: vi.fn(),
      setLegendaryActionPrompt: vi.fn(),
      setLogs: vi.fn(),
      setInitiativeShown: vi.fn(),
      setError: vi.fn(),
      onCombatEnded: vi.fn(),
      showDice: vi.fn(),
      triggerAiTurn: vi.fn(),
      isPlayerTurn: vi.fn(c => c?.turn_order?.[c.current_turn_index]?.is_player === true),
      ...overrides,
    }
    return { deps, aiTimer, ...renderHook(() => useCombatLoader(deps)) }
  }

  function renderStrictLoader(overrides = {}) {
    const aiTimer = { current: null }
    const deps = {
      sessionId: 'sess-1',
      initiativeShown: true,
      aiTimer,
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLairActionPrompt: vi.fn(),
      setLegendaryActionPrompt: vi.fn(),
      setLogs: vi.fn(),
      setInitiativeShown: vi.fn(),
      setError: vi.fn(),
      onCombatEnded: vi.fn(),
      showDice: vi.fn(),
      triggerAiTurn: vi.fn(),
      isPlayerTurn: vi.fn(c => c?.turn_order?.[c.current_turn_index]?.is_player === true),
      ...overrides,
    }
    return {
      deps,
      aiTimer,
      ...renderHook(() => useCombatLoader(deps), { wrapper: StrictMode }),
    }
  }

  it('shares one initial request pair across the StrictMode lifecycle and applies it from the live mount', async () => {
    const combatResponse = deferred()
    const sessionResponse = deferred()
    getCombatMock.mockReturnValue(combatResponse.promise)
    getSessionMock.mockReturnValue(sessionResponse.promise)
    const { deps, aiTimer } = renderStrictLoader()

    expect(getCombatMock).toHaveBeenCalledTimes(1)

    await act(async () => {
      combatResponse.resolve({
        round_number: 2,
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      })
      await combatResponse.promise
      await Promise.resolve()
    })
    expect(getSessionMock).toHaveBeenCalledTimes(1)

    await act(async () => {
      sessionResponse.resolve({ player: { id: 'char-1' }, logs: [] })
      await sessionResponse.promise
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getCombatMock).toHaveBeenCalledTimes(1)
    expect(getSessionMock).toHaveBeenCalledTimes(1)
    expect(deps.setCombat).toHaveBeenCalledTimes(1)
    expect(deps.setSession).toHaveBeenCalledTimes(1)
    expect(deps.setPlayerId).toHaveBeenCalledWith('char-1')
    expect(aiTimer.current).not.toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).toHaveBeenCalledTimes(1)
  })

  it('confirms a committed AI action with a new GET even when an older read is in progress', async () => {
    const olderRequest = deferred()
    const stale = { combat_revision: 10, round_number: 1, current_turn_index: 0, reaction_pending: true }
    const current = { ...stale, combat_revision: 11, reaction_pending: false }
    getCombatMock.mockReturnValueOnce(olderRequest.promise).mockResolvedValue(current)
    getSessionMock.mockResolvedValue({ combat_revision: 11, player: { id: 'char-1' }, logs: [] })
    const { result } = renderLoader({ canDriveAiTurns: false })
    expect(getCombatMock).toHaveBeenCalledTimes(1)

    let confirmed
    await act(async () => {
      const confirmation = result.current.loadCombat({ throwOnError: true, scheduleAi: false, fresh: true })
      await Promise.resolve()
      olderRequest.resolve(stale)
      confirmed = await confirmation
    })

    expect(getCombatMock).toHaveBeenCalledTimes(2)
    expect(confirmed.combat).toEqual(current)
  })

  it('recovers an offline snapshot automatically without reissuing an AI turn', async () => {
    getCombatMock.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({
      round_number: 2, current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { deps, unmount } = renderLoader()
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(deps.setError).toHaveBeenCalledWith(expect.stringContaining('正在自动重试'))
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(deps.setCombat).toHaveBeenCalledTimes(1)
    expect(getCombatMock).toHaveBeenCalledTimes(2)
    const clearOwnNotice = deps.setError.mock.calls.at(-1)[0]
    expect(clearOwnNotice('暂时无法同步战场。正在自动重试，也可以点击“重新连接”。')).toBe('')
    expect(clearOwnNotice('行动结果待确认')).toBe('行动结果待确认')
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
    unmount()
  })

  it('starts one StrictMode request pair for each session id', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { deps, rerender } = renderStrictLoader()

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    deps.sessionId = 'sess-2'
    rerender()
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getCombatMock.mock.calls).toEqual([['sess-1'], ['sess-2']])
    expect(getSessionMock.mock.calls).toEqual([['sess-1'], ['sess-2']])
  })

  it('removes a failed StrictMode request so the same session can retry', async () => {
    getCombatMock
      .mockRejectedValueOnce(new Error('temporary outage'))
      .mockResolvedValueOnce({
        round_number: 2,
        current_turn_index: 0,
        turn_order: [{ character_id: 'char-1', is_player: true }],
      })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { result, deps } = renderStrictLoader()

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(getCombatMock).toHaveBeenCalledTimes(1)
    expect(deps.setError).toHaveBeenCalledWith(expect.stringContaining('重新连接'))

    await act(async () => {
      await result.current.loadCombat({ throwOnError: true })
    })

    expect(getCombatMock).toHaveBeenCalledTimes(2)
    expect(getSessionMock).toHaveBeenCalledTimes(1)
    expect(deps.setCombat).toHaveBeenCalledTimes(1)
  })

  it('expires an abandoned pending request without poisoning a later mount', async () => {
    const abandonedCombat = deferred()
    const liveCombat = deferred()
    getCombatMock
      .mockReturnValueOnce(abandonedCombat.promise)
      .mockReturnValue(liveCombat.promise)
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const first = renderStrictLoader()

    expect(getCombatMock).toHaveBeenCalledTimes(1)
    first.unmount()
    await act(async () => {
      await Promise.resolve()
    })

    const second = renderStrictLoader()
    expect(getCombatMock).toHaveBeenCalledTimes(2)

    await act(async () => {
      abandonedCombat.resolve({
        round_number: 2,
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-old', is_player: false }],
      })
      liveCombat.resolve({
        round_number: 2,
        current_turn_index: 0,
        turn_order: [{ character_id: 'char-1', is_player: true }],
      })
      await abandonedCombat.promise
      await liveCombat.promise
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(second.deps.setCombat).toHaveBeenCalledTimes(1)
    expect(second.deps.setCombat).toHaveBeenCalledWith(expect.objectContaining({
      turn_order: [expect.objectContaining({ character_id: 'char-1' })],
    }))
  })


  it('does not share a pending snapshot with an immediate remount using a different credential', async () => {
    const prior = deferred()
    const oldBoard = { combat_id: 'same-battle', combat_revision: 10, round_number: 2, reaction_pending: true }
    const newBoard = { combat_id: 'same-battle', combat_revision: 11, round_number: 2 }
    getCombatMock.mockReturnValueOnce(prior.promise).mockResolvedValueOnce(newBoard)
    getSessionMock.mockResolvedValue({ player: { id: 'current-player' }, logs: [] })

    localStorage.setItem('token', 'previous-account-fixture')
    const first = renderStrictLoader()
    first.unmount()
    localStorage.setItem('token', 'current-account-fixture')
    const current = renderStrictLoader()
    await act(async () => { prior.resolve(oldBoard) })

    expect(getCombatMock).toHaveBeenCalledTimes(2)
    expect(getSessionMock).toHaveBeenCalledTimes(1)
    expect(first.deps.setCombat).not.toHaveBeenCalled()
    expect(current.deps.setCombat).toHaveBeenCalledExactlyOnceWith(newBoard)
  })

  it.each(['before-session-request', 'after-session-request'])(
    'ignores a stale snapshot during the storage-event gap (%s)', async phase => {
      const prior = deferred()
      const board = { combat_id: 'same-battle', round_number: 2, reaction_pending: true }
      const session = { player: { id: 'previous-player' }, logs: [] }
      if (phase === 'before-session-request') {
        getCombatMock.mockReturnValueOnce(prior.promise)
        getSessionMock.mockResolvedValue(session)
      } else {
        getCombatMock.mockResolvedValueOnce(board)
        getSessionMock.mockReturnValueOnce(prior.promise)
      }

      localStorage.setItem('token', 'previous-account-fixture')
      const current = renderLoader()
      await act(async () => {})
      localStorage.setItem('token', 'current-account-fixture')
      if (phase === 'after-session-request') act(() => {
        window.dispatchEvent(new StorageEvent('storage', { key: 'token' }))
      })
      await act(async () => { prior.resolve(phase === 'before-session-request' ? board : session) })

      expect(getSessionMock).toHaveBeenCalledTimes(phase === 'before-session-request' ? 0 : 1)
      expect(current.deps.setCombat).not.toHaveBeenCalled()
      expect(current.deps.setSession).not.toHaveBeenCalled()
      expect(current.deps.setReactionPrompt).not.toHaveBeenCalled()
      expect(current.deps.triggerAiTurn).not.toHaveBeenCalled()
    })

  it('routes a standalone post-combat session snapshot through revision acceptance', async () => {
    const combatResponse = deferred()
    const sessionSnapshot = { session_revision: 9, player: { id: 'char-1' }, game_state: {} }
    const revisionSync = {
      beginSnapshot: vi.fn(resource => resource === 'post-combat-session' ? 73 : 71),
      acceptSnapshot: vi.fn(() => ({ accepted: false, reason: 'stale_revision' })),
      acceptSnapshotBatch: vi.fn(),
      cancelSnapshot: vi.fn(),
    }
    getCombatMock.mockReturnValue(combatResponse.promise)
    getSessionMock.mockResolvedValue(sessionSnapshot)
    const { result, deps, unmount } = renderLoader({ revisionSync })

    let loaded
    await act(async () => {
      loaded = await result.current.loadSessionSnapshot()
    })

    expect(revisionSync.beginSnapshot).toHaveBeenCalledWith('post-combat-session')
    expect(revisionSync.acceptSnapshot).toHaveBeenCalledWith({
      domain: 'session',
      resource: 'post-combat-session',
      revision: 9,
      requestToken: 73,
    })
    expect(loaded).toBeNull()
    expect(deps.setSession).not.toHaveBeenCalled()
    unmount()
  })

  it('issues only one initial snapshot request pair when initiative state and callbacks change', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true, initiative: 14, d20: 12 }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { deps, rerender } = renderLoader()

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(getCombatMock).toHaveBeenCalledTimes(1)
    expect(getSessionMock).toHaveBeenCalledTimes(1)

    deps.initiativeShown = true
    deps.triggerAiTurn = vi.fn()
    rerender()
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(getCombatMock).toHaveBeenCalledTimes(1)
    expect(getSessionMock).toHaveBeenCalledTimes(1)
  })

  it('accepts combat and session snapshots as one batch before applying either', async () => {
    const revisionSync = {
      beginSnapshot: vi.fn(resource => resource === 'combat' ? 11 : 12),
      acceptSnapshotBatch: vi.fn(() => ({ accepted: false, reason: 'stale_revision' })),
    }
    getCombatMock.mockResolvedValue({
      combat_revision: 8,
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }],
    })
    getSessionMock.mockResolvedValue({
      session_revision: 5,
      player: { id: 'char-1' },
      logs: [],
    })
    const { result, deps } = renderLoader({ revisionSync })

    let loaded
    await act(async () => {
      loaded = await result.current.loadCombat()
    })

    expect(revisionSync.beginSnapshot).toHaveBeenCalledWith('combat')
    expect(revisionSync.beginSnapshot).toHaveBeenCalledWith('session')
    expect(revisionSync.acceptSnapshotBatch).toHaveBeenCalledWith([
      { domain: 'combat', resource: 'combat', revision: 8, requestToken: 11 },
      { domain: 'session', resource: 'session', revision: 5, requestToken: 12 },
    ])
    expect(loaded).toBeNull()
    expect(deps.setCombat).not.toHaveBeenCalled()
    expect(deps.setSession).not.toHaveBeenCalled()
  })

  it.each(['superseded_request', 'stale_revision'])('refetches a command confirmation rejected by %s without applying rejected data', async reason => {
    const revisionSync = { beginSnapshot: vi.fn(), acceptSnapshotBatch: vi.fn(() => ({ accepted: true })) }
    const initial = { combat_revision: 1, round_number: 1, current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }] }
    getCombatMock.mockResolvedValue(initial)
    getSessionMock.mockResolvedValue({ session_revision: 1, player: { id: 'char-1' }, logs: [] })
    const { result, deps } = renderLoader({ revisionSync })
    await act(async () => { await Promise.resolve() })
    deps.setCombat.mockClear()
    const current = { ...initial, combat_revision: 3, round_number: 2 }
    getCombatMock.mockResolvedValueOnce({ ...initial, combat_revision: 2 }).mockResolvedValueOnce(current)
    revisionSync.acceptSnapshotBatch.mockReturnValueOnce({ accepted: false,
      results: [{ accepted: false, reason }, { accepted: true }] }).mockReturnValueOnce({ accepted: true })
    let confirmed
    await act(async () => { confirmed = await result.current.loadCombat({ throwOnError: true, scheduleAi: false }) })
    expect(confirmed.combat).toEqual(current)
    expect(deps.setCombat).toHaveBeenCalledExactlyOnceWith(current)
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
    expect(getCombatMock).toHaveBeenCalledTimes(3)
  })

  it.each([['stale_revision', 3], ['stale_generation', 1]])('keeps recovery pending when %s cannot yield a current snapshot', async (reason, attempts) => {
    getCombatMock.mockResolvedValue({ combat_revision: 2, round_number: 2 })
    getSessionMock.mockResolvedValue({ session_revision: 2, player: { id: 'char-1' }, logs: [] })
    const revisionSync = { beginSnapshot: vi.fn(), acceptSnapshotBatch: vi.fn(() => ({ accepted: false, reason })) }
    const { result, deps } = renderLoader({ revisionSync })
    await act(async () => { await Promise.resolve() })
    const before = getCombatMock.mock.calls.length
    let confirmed
    await act(async () => { confirmed = await result.current.loadCombat({ throwOnError: true, scheduleAi: false }) })
    expect(confirmed).toBeNull()
    expect(getCombatMock.mock.calls.length - before).toBe(attempts)
    expect(deps.setCombat).not.toHaveBeenCalled()
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('does not apply combat state or schedule AI work after unmount', async () => {
    const combatResponse = deferred()
    const revisionSync = {
      beginSnapshot: vi.fn(resource => resource === 'combat' ? 33 : 34),
      acceptSnapshotBatch: vi.fn(),
      cancelSnapshot: vi.fn(),
    }
    getCombatMock.mockReturnValue(combatResponse.promise)
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { deps, unmount, aiTimer } = renderLoader({ revisionSync })
    expect(getCombatMock).toHaveBeenCalledWith('sess-1')

    unmount()
    await act(async () => {
      combatResponse.resolve({
        round_number: 2,
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_player: false }],
      })
      await combatResponse.promise
      await Promise.resolve()
    })

    expect(deps.setCombat).not.toHaveBeenCalled()
    expect(deps.setSession).not.toHaveBeenCalled()
    expect(aiTimer.current).toBeNull()
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
    expect(revisionSync.cancelSnapshot).toHaveBeenCalledWith(33)
    expect(revisionSync.cancelSnapshot).toHaveBeenCalledWith(34)
  })


  it('loads combat/session data and shows the settled first-round initiative result', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true, initiative: 14, d20: 12 }],
      turn_states: { 'char-1': { action_used: false } },
    })
    getSessionMock.mockResolvedValue({
      player: {
        id: 'char-1',
        char_class: 'Wizard',
        level: 3,
      },
      logs: [],
    })

    const { result, deps } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(getCombatMock).toHaveBeenCalledWith('sess-1')
    expect(getSessionMock).toHaveBeenCalledWith('sess-1')
    expect(deps.setPlayerId).toHaveBeenCalledWith('char-1')
    expect(deps.setInitiativeShown).toHaveBeenCalledWith(true)
    expect(deps.showDice).toHaveBeenCalledWith({ faces: 20, result: 12, label: '先攻检定' })
  })

  it('shows the controlled player initiative when reloading a multiplayer combat', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 1,
      current_turn_index: 0,
      turn_order: [
        { character_id: 'host-char', is_player: true, initiative: 18, d20: 17 },
        { character_id: 'guest-char', is_player: true, initiative: 12, d20: 11 },
      ],
      turn_states: {
        'guest-char': { action_used: false },
      },
    })
    getSessionMock.mockResolvedValue({
      player: {
        id: 'guest-char',
        char_class: 'Wizard',
        level: 3,
      },
      logs: [],
    })

    const { result, deps } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(deps.setPlayerId).toHaveBeenCalledWith('guest-char')
    expect(deps.setTurnState).toHaveBeenCalledWith({ action_used: false })
    expect(deps.setInitiativeShown).toHaveBeenCalledWith(true)
    expect(deps.showDice).toHaveBeenCalledWith({ faces: 20, result: 11, label: '先攻检定' })
    expect(deps.showDice).not.toHaveBeenCalledWith({ faces: 20, result: 17, label: '先攻检定' })
  })

  it('schedules ai turns when fresh combat is not on a player turn', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps, aiTimer } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(aiTimer.current).not.toBeNull()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).toHaveBeenCalled()
  })

  it('does not schedule ai turns while the controlled player has a pending reaction', async () => {
    const pendingReaction = {
      trigger: 'incoming_attack',
      attacker_id: 'enemy-1',
      available_reactions: [{ type: 'shield' }],
    }
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      turn_states: {
        'char-1': { pending_attack_reaction: pendingReaction },
      },
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps, aiTimer } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(deps.setReactionPrompt).toHaveBeenCalledWith({
      ...pendingReaction,
      reactor_character_id: 'char-1',
      target_id: 'enemy-1',
    })
    expect(aiTimer.current).toBeNull()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('waits for a private guest reaction and resumes the same enemy turn once cleared', async () => {
    const combat = { round_number: 2, current_turn_index: 0, reaction_pending: true,
      turn_order: [{ character_id: 'enemy-1', is_player: false }], turn_states: {} }
    getCombatMock.mockResolvedValue(combat)
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { result, deps, aiTimer } = renderLoader()
    await act(async () => { await result.current.loadCombat() })
    expect(aiTimer.current).toBeNull()
    expect(deps.setReactionPrompt).toHaveBeenCalledWith(null)
    getCombatMock.mockResolvedValue({ ...combat, reaction_pending: false })
    await act(async () => { await result.current.loadCombat() })
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(deps.triggerAiTurn).toHaveBeenCalledOnce()
  })

  it('clears stale boss prompts while loading a combat snapshot without prompt fields', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'char-1', is_player: true }],
      turn_states: { 'char-1': { action_used: false } },
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(deps.setLairActionPrompt).toHaveBeenCalledWith(null)
    expect(deps.setLegendaryActionPrompt).toHaveBeenCalledWith(null)
  })

  it('does not schedule ai turns while a boss control prompt is restored', async () => {
    const lairPrompt = {
      trigger: 'lair_action',
      source_id: 'dragon-lair',
      actions: [{ id: 'quake', name: 'Quake' }],
    }
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
      lair_action_prompt: lairPrompt,
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps, aiTimer } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(deps.setLairActionPrompt).toHaveBeenCalledWith(lairPrompt)
    expect(deps.setLegendaryActionPrompt).toHaveBeenCalledWith(null)
    expect(aiTimer.current).toBeNull()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('replaces a pending ai timer when combat reloads on the same ai turn', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps, aiTimer } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })
    const firstTimer = aiTimer.current
    expect(firstTimer).not.toBeNull()

    await act(async () => {
      await result.current.loadCombat()
    })
    expect(aiTimer.current).not.toBeNull()
    expect(aiTimer.current).not.toBe(firstTimer)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).toHaveBeenCalledTimes(1)
  })

  it('clears a pending ai timer when reload restores a player turn', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps, aiTimer } = renderLoader()

    await act(async () => {
      await result.current.loadCombat()
    })
    expect(aiTimer.current).not.toBeNull()

    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 1,
      turn_order: [
        { character_id: 'enemy-1', is_player: false },
        { character_id: 'char-1', is_player: true },
      ],
      turn_states: { 'char-1': { action_used: false } },
    })

    await act(async () => {
      await result.current.loadCombat()
    })
    expect(aiTimer.current).toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('does not schedule multiplayer ai turns on non-driver clients', async () => {
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })

    const { result, deps, aiTimer } = renderLoader({ canDriveAiTurns: false })

    await act(async () => {
      await result.current.loadCombat()
    })

    expect(aiTimer.current).toBeNull()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('rechecks realtime synchronization before a queued AI timer fires', async () => {
    let syncBlocked = false
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { result, deps } = renderLoader({
      isSyncBlocked: vi.fn(() => syncBlocked),
    })

    await act(async () => {
      await result.current.loadCombat()
    })
    syncBlocked = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })

    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('rechecks current driver authority before a queued AI timer fires', async () => {
    let hasAuthority = true
    getCombatMock.mockResolvedValue({
      round_number: 2,
      current_turn_index: 0,
      turn_order: [{ character_id: 'enemy-1', is_player: false }],
    })
    getSessionMock.mockResolvedValue({ player: { id: 'char-1' }, logs: [] })
    const { result, deps } = renderLoader({
      canDriveAiTurnsNow: vi.fn(() => hasAuthority),
    })

    await act(async () => {
      await result.current.loadCombat()
    })
    hasAuthority = false
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })

    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('treats missing combat state as ended and returns through the cleanup path', async () => {
    getCombatMock.mockRejectedValue(new Error('当前没有进行中的战斗'))
    getSessionMock.mockResolvedValue({ game_state: {}, combat_revision: 4, session_revision: 2 })
    const { result, deps, aiTimer } = renderLoader()
    aiTimer.current = setTimeout(() => {}, 1000)

    await act(async () => {
      expect(await result.current.loadCombat()).toEqual({ combat: null, combatEnded: true })
    })

    expect(aiTimer.current).toBeNull()
    expect(deps.onCombatEnded).toHaveBeenCalledWith('ended')
    expect(deps.setError).not.toHaveBeenCalled()
    expect(getSessionMock).toHaveBeenCalled()
  })

  it.each(['objective_success', 'objective_failed'])('restores saved %s after combat deletion without driving AI', async outcome => {
    getCombatMock.mockRejectedValue(new Error('当前没有进行中的战斗'))
    const session = { combat_active: false, combat_revision: 12,
      game_state: { last_encounter_result: { outcome, summary: '已保存的遭遇结果' } } }
    getSessionMock.mockResolvedValue(session)
    const { deps } = renderLoader()
    await act(async () => { await Promise.resolve() })
    expect(deps.setSession).toHaveBeenCalledWith(session)
    expect(deps.onCombatEnded).toHaveBeenCalledWith(outcome)
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
    expect(deps.showDice).not.toHaveBeenCalled()
  })

  it('retries a failed result read after a missing combat, without declaring it ended prematurely', async () => {
    getCombatMock.mockRejectedValue(new Error('当前没有进行中的战斗'))
    getSessionMock.mockRejectedValue(new Error('offline'))
    const { deps } = renderLoader()
    await act(async () => { await Promise.resolve() })
    expect(deps.onCombatEnded).not.toHaveBeenCalled()
    getSessionMock.mockResolvedValue({ combat_active: false,
      game_state: { last_encounter_result: { outcome: 'objective_success' } } })
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(deps.onCombatEnded).toHaveBeenCalledWith('objective_success')
    expect(deps.triggerAiTurn).not.toHaveBeenCalled()
  })

  it('does not apply a stale battle snapshot when the subsequent session has ended', async () => {
    getCombatMock.mockResolvedValue({ combat_revision: 11, round_number: 7 })
    getSessionMock.mockResolvedValue({ combat_active: false, combat_revision: 12,
      game_state: { last_encounter_result: { outcome: 'objective_failed' } } })
    const { deps } = renderLoader()
    await act(async () => { await Promise.resolve() })
    expect(deps.setCombat).not.toHaveBeenCalled()
    expect(deps.onCombatEnded).toHaveBeenCalledWith('objective_failed')
  })

  it('rethrows non-terminal recovery failures after reporting the existing error', async () => {
    getCombatMock.mockRejectedValue(new Error('combat recovery failed'))
    const { result, deps } = renderLoader()

    await act(async () => {
      await expect(result.current.loadCombat({ throwOnError: true })).rejects.toThrow(
        'combat recovery failed',
      )
    })

    expect(deps.setError).toHaveBeenCalledWith(expect.stringContaining('重新连接'))
  })

  it('cancels both snapshot tokens when combat loading fails before the pair is accepted', async () => {
    const revisionSync = {
      beginSnapshot: vi.fn(resource => resource === 'combat' ? 61 : 62),
      acceptSnapshotBatch: vi.fn(),
      cancelSnapshot: vi.fn(),
    }
    getCombatMock.mockRejectedValue(new Error('offline'))
    const { deps } = renderLoader({ revisionSync })

    await act(async () => { await Promise.resolve() })

    expect(deps.setError).toHaveBeenCalledWith(expect.stringContaining('正在自动重试'))
    expect(revisionSync.cancelSnapshot).toHaveBeenCalledWith(61)
    expect(revisionSync.cancelSnapshot).toHaveBeenCalledWith(62)
    expect(revisionSync.acceptSnapshotBatch).not.toHaveBeenCalled()
  })
})
