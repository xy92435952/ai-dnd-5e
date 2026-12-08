// Keep delivery recovery separate from issuing a new fictional action.
export function createAdventureCommands(api, {
  streamAction = null,
  storage = () => sessionStorage,
  userId = () => {
    const user = JSON.parse(localStorage.getItem('user') || '{}') || {}
    return user.user_id || user.id || 'anonymous'
  },
} = {}) {
  const running = new Set()
  const key = (sessionId, owner = userId()) => `adventure-action:${owner}:${sessionId}`
  const notify = () => window.dispatchEvent(new Event('adventure-action-change'))
  const pending = (sessionId, owner) => storage().getItem(key(sessionId, owner))
  const draft = (sessionId, owner) => storage().getItem(key(sessionId, owner) + ':draft')
  // Keep client-only failure state separate from the exact command sent to the API.
  const retryable = (sessionId, owner) => {
    const saved = pending(sessionId, owner)
    return Boolean(saved && storage().getItem(key(sessionId, owner) + ':retryable') === saved)
  }
  const markRetryable = storageKey => {
    storage().setItem(storageKey + ':retryable', storage().getItem(storageKey))
    notify()
  }
  const markUncertain = storageKey => {
    if (storage().getItem(storageKey + ':retryable') === null) return
    storage().removeItem(storageKey + ':retryable')
    notify()
  }
  const clear = (storageKey, keepDraft = false) => {
    storage().removeItem(storageKey)
    storage().removeItem(storageKey + ':retryable')
    if (!keepDraft) storage().removeItem(storageKey + ':draft')
    notify()
  }
  const exclusively = async (storageKey, work) => {
    if (running.has(storageKey)) throw new Error('上一行动正在确认，请稍候')
    running.add(storageKey)
    try { return await work() } finally { running.delete(storageKey) }
  }
  const snapshot = sessionId => api.get(`/game/sessions/${sessionId}`, { timeout: 15000 })
  const receipt = async (command, storageKey) => {
    const result = await api.get(`/game/sessions/${command.session_id}/action-receipt`, {
      params: { key: command.idempotency_key },
      timeout: 15000,
    })
    // A newer server receipt supersedes an earlier no-commit response.
    if (result.status !== 'not_found') markUncertain(storageKey)
    return result
  }

  return {
    pending,
    draft,
    retryable,
    inspect: sessionId => {
      const storageKey = key(sessionId)
      return exclusively(storageKey, async () => {
        const saved = storage().getItem(storageKey)
        if (!saved) return { status: 'idle' }
        const command = JSON.parse(saved)
        const { status } = await receipt(command, storageKey)
        if (status !== 'completed') return { status, command }
        const current = await snapshot(sessionId)
        clear(storageKey)
        return { status, command, session: current }
      })
    },
    reconcile: async (sessionId, current) => {
      const storageKey = key(sessionId)
      const saved = storage().getItem(storageKey)
      if (saved) {
        const command = JSON.parse(saved)
        try {
          if ((await receipt(command, storageKey)).status === 'completed') {
            const latest = await snapshot(sessionId)
            clear(storageKey)
            return latest
          }
        } catch { /* Keep confirmation available if the receipt read fails. */ }
      }
      return current
    },
    run: (command, callbacks) => {
      command = { ...command, idempotency_key: command.idempotency_key || crypto.randomUUID() }
      const storageKey = key(command.session_id)
      return exclusively(storageKey, async () => {
        if (storage().getItem(storageKey)) throw new Error('请先确认上一行动的结果，再声明新行动')
        storage().setItem(storageKey, JSON.stringify(command))
        storage().removeItem(storageKey + ':retryable')
        if (!command.resolution_id) storage().setItem(storageKey + ':draft', command.action_text)
        notify()
        try {
          const usesStream = streamAction && (callbacks?.onStageCue || callbacks?.onNarrativeBeat)
          const streamed = usesStream ? await streamAction(command, callbacks) : null
          const result = streamed ?? await api.post('/game/action', command)
          if (result?.retryable) markRetryable(storageKey)
          else clear(storageKey)
          return result
        } catch (error) {
          // These responses prove rejection. A timeout, conflict or server error
          // can still follow a successful commit, so retain the original intent.
          if ([400, 401, 403, 404, 422].includes(error.status)) clear(storageKey, true)
          throw error
        }
      })
    },
    recover: sessionId => {
      const storageKey = key(sessionId)
      return exclusively(storageKey, async () => {
        const saved = storage().getItem(storageKey)
        if (!saved) return { session: await snapshot(sessionId), status: 'completed' }
        const command = JSON.parse(saved)
        const { status } = await receipt(command, storageKey)
        if (status === 'pending') throw new Error('上一行动仍在处理，请稍后再次确认')
        if (status === 'unknown') {
          return { session: await snapshot(sessionId), status, command }
        }
        if (!['not_found', 'completed'].includes(status)) throw new Error('暂时无法确认行动状态，请稍后再试。')
        let result
        if (status === 'not_found') {
          // If the original request arrives late, the same key still prevents a
          // second settlement. Never rebuild actor/choice/context from current UI.
          // If this new attempt loses its response, its outcome is uncertain again.
          markUncertain(storageKey)
          try {
            result = await api.post('/game/action', command)
          } catch (error) {
            if ([400, 401, 403, 404, 422].includes(error.status)) {
              const current = await snapshot(sessionId)
              clear(storageKey, true)
              return { session: current, status: 'rejected', message: error.message, command }
            }
            throw error
          }
        }
        if (result?.retryable) {
          markRetryable(storageKey)
          return { status: 'not_committed', command }
        }
        const current = await snapshot(sessionId)
        clear(storageKey)
        return { session: current, status: 'completed', command }
      })
    },
    acknowledgeUnknown: sessionId => {
      const storageKey = key(sessionId)
      return exclusively(storageKey, async () => {
        const saved = storage().getItem(storageKey)
        if (!saved) return
        const command = JSON.parse(saved)
        const { status } = await receipt(command, storageKey)
        if (!['unknown', 'completed'].includes(status)) throw new Error('行动状态已经变化，请重新确认')
        await snapshot(sessionId)
        // Explicit acknowledgement only; it never executes the uncertain action.
        clear(storageKey)
        return { status: 'acknowledged', command }
      })
    },
  }
}
