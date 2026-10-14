// Keep delivery recovery separate from issuing a new fictional action.
export function createAdventureCommands(api, {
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
  const clear = (storageKey, keepDraft = false) => {
    storage().removeItem(storageKey)
    if (!keepDraft) storage().removeItem(storageKey + ':draft')
    notify()
  }
  const exclusively = async (storageKey, work) => {
    if (running.has(storageKey)) throw new Error('上一行动正在确认，请稍候')
    running.add(storageKey)
    try { return await work() } finally { running.delete(storageKey) }
  }
  const snapshot = sessionId => api.get(`/game/sessions/${sessionId}`, { timeout: 15000 })
  const receipt = command => api.get(`/game/sessions/${command.session_id}/action-receipt`, {
    params: { key: command.idempotency_key },
    timeout: 15000,
  })

  return {
    pending,
    draft,
    inspect: sessionId => {
      const storageKey = key(sessionId)
      return exclusively(storageKey, async () => {
        const saved = storage().getItem(storageKey)
        if (!saved) return { status: 'idle' }
        const command = JSON.parse(saved)
        const { status } = await receipt(command)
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
          if ((await receipt(command)).status === 'completed') {
            const latest = await snapshot(sessionId)
            clear(storageKey)
            return latest
          }
        } catch { /* Keep confirmation available if the receipt read fails. */ }
      }
      return current
    },
    run: command => {
      command = { ...command, idempotency_key: command.idempotency_key || crypto.randomUUID() }
      const storageKey = key(command.session_id)
      return exclusively(storageKey, async () => {
        if (storage().getItem(storageKey)) throw new Error('请先确认上一行动的结果，再声明新行动')
        storage().setItem(storageKey, JSON.stringify(command))
        if (!command.resolution_id) storage().setItem(storageKey + ':draft', command.action_text)
        notify()
        try {
          const result = await api.post('/game/action', command)
          clear(storageKey, Boolean(result?.retryable))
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
        const { status } = await receipt(command)
        if (status === 'pending') throw new Error('上一行动仍在处理，请稍后再次确认')
        if (status === 'unknown') {
          return { session: await snapshot(sessionId), status, command }
        }
        let result
        if (status === 'not_found') {
          // If the original request arrives late, the same key still prevents a
          // second settlement. Never rebuild actor/choice/context from current UI.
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
        const current = await snapshot(sessionId)
        clear(storageKey, Boolean(result?.retryable))
        return { session: current, status: result?.retryable ? 'not_committed' : 'completed', command }
      })
    },
    acknowledgeUnknown: sessionId => {
      const storageKey = key(sessionId)
      return exclusively(storageKey, async () => {
        const saved = storage().getItem(storageKey)
        if (!saved) return
        const command = JSON.parse(saved)
        const { status } = await receipt(command)
        if (!['unknown', 'completed'].includes(status)) throw new Error('行动状态已经变化，请重新确认')
        await snapshot(sessionId)
        // Explicit acknowledgement only; it never executes the uncertain action.
        clear(storageKey)
        return { status: 'acknowledged', command }
      })
    },
  }
}
