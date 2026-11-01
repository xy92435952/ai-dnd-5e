// Save the exact intent before sending. A retry never creates a new casting
// interval; another device can recover committed progress from the private view.
export function createLongCastingCommands(api, storage = () => sessionStorage) {
  const fallback = new Map(), running = new Set()
  const key = (session, actor, user) => `long-casting:${user}:${session}:${actor}`
  const read = id => {
    let raw
    try { raw = fallback.has(id) ? fallback.get(id) : storage().getItem(id) } catch { return null }
    if (!raw) return null
    try {
      const saved = JSON.parse(raw)
      if (['start', 'continue', 'cancel', 'reaction', 'touch', 'search'].includes(saved.operation) && saved.body?.request_id && saved.body?.character_id) return raw
    } catch { /* A damaged local draft must not prevent reading server progress. */ }
    try { storage().removeItem(id); fallback.delete(id) } catch { fallback.set(id, null) }
    return null
  }
  const save = (id, value) => {
    const raw = value ? JSON.stringify(value) : null
    try {
      if (raw) storage().setItem(id, raw)
      else storage().removeItem(id)
      fallback.delete(id)
    } catch { fallback.set(id, raw) }
    window.dispatchEvent(new Event('long-casting-change'))
  }
  const view = (session, actor, offset = 0, metamagic = '', learningSource = '') => api.get(`/game/sessions/${session}/casting/${actor}?offset=${offset}${metamagic ? `&metamagic=${encodeURIComponent(metamagic)}` : ''}${learningSource ? `&learning_source=${encodeURIComponent(learningSource)}` : ''}`)
  const send = async (session, actor, id, command) => {
    let result
    try {
      result = await api.post(`/game/sessions/${session}/casting/${command.operation}`, command.body)
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) save(id, null)
      throw error
    }
    const fresh = await view(session, actor)
    save(id, null)
    return { result, view: fresh }
  }
  const exclusively = async (id, task) => {
    if (running.has(id)) throw new Error('正在确认这次施法，请稍候。')
    running.add(id)
    try { return await task() } finally { running.delete(id) }
  }
  return {
    view,
    pending: (session, actor, user) => read(key(session, actor, user)),
    recover: (session, actor, user) => {
      const id = key(session, actor, user)
      return exclusively(id, async () => {
        const saved = read(id)
        return saved ? send(session, actor, id, JSON.parse(saved)) : { view: await view(session, actor) }
      })
    },
    run: (session, actor, user, operation, intent = {}) => {
      const id = key(session, actor, user)
      return exclusively(id, async () => {
        if (read(id)) throw new Error('上次施法操作尚未确认，请先取回原结果。')
        const fresh = await view(session, actor, 0, operation === 'start' ? intent.metamagic : '', operation === 'start' ? intent.learning_source : '')
        if (operation === 'reaction' && (fresh.reaction?.casting_id !== intent.casting_id ||
          fresh.reaction?.pending_reaction_id !== intent.pending_reaction_id)) {
          throw new Error('当前反制选择已经变化，请刷新后重新选择。')
        }
        if (!['start', 'reaction', 'touch', 'search'].includes(operation) && fresh.casting?.casting_id !== intent.casting_id) {
          throw new Error('当前施法已经变化，请刷新后重新选择。')
        }
        const command = { operation, body: {
          ...(['cancel', 'reaction'].includes(operation) ? {} : fresh.clock), ...intent,
          character_id: actor, request_id: crypto.randomUUID(),
        } }
        save(id, command)
        return send(session, actor, id, command)
      })
    },
  }
}
