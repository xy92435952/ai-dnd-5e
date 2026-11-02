// Persist the exact request before POST, including when only the subsequent GET fails.
export function createWorldBanishmentReturnCommands(api, storage = () => sessionStorage) {
  const fallback = new Map(), running = new Set()
  const key = (session, actor, user) => `world-return:${user}:${session}:${actor}`
  const read = id => {
    let raw
    try { raw = fallback.has(id) ? fallback.get(id) : storage().getItem(id) } catch { return null }
    if (!raw) return null
    try {
      const body = JSON.parse(raw)
      if (body.request_id && body.character_id && body.return_id) return raw
    } catch { /* Corrupt drafts cannot replace server records. */ }
    try { storage().removeItem(id); fallback.delete(id) } catch { fallback.set(id, null) }
    return null
  }
  const save = (id, body) => {
    const raw = body ? JSON.stringify(body) : null
    try {
      if (raw) storage().setItem(id, raw)
      else storage().removeItem(id)
      fallback.delete(id)
    } catch { fallback.set(id, raw) }
    window.dispatchEvent(new Event('world-banishment-return-change'))
  }
  const view = (session, actor) => api.get(`/game/sessions/${session}/banishment-returns/${actor}`)
  const send = async (session, actor, id, body) => {
    let result
    try { result = await api.post(`/game/sessions/${session}/banishment-returns`, body) }
    catch (error) {
      if (error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) save(id, null)
      throw error
    }
    const fresh = await view(session, actor)
    save(id, null)
    return { result, view: fresh }
  }
  const exclusively = async (id, task) => {
    if (running.has(id)) throw new Error('正在确认这次返场，请稍候。')
    running.add(id)
    try { return await task() } finally { running.delete(id) }
  }
  return {
    view,
    pending: (session, actor, user) => read(key(session, actor, user)),
    recover: (session, actor, user) => {
      const id = key(session, actor, user)
      return exclusively(id, async () => {
        const original = read(id)
        return original ? send(session, actor, id, JSON.parse(original)) : { view: await view(session, actor) }
      })
    },
    run: (session, actor, user, returnId, operation = 'return') => {
      const id = key(session, actor, user)
      return exclusively(id, async () => {
        if (read(id)) throw new Error('上次返场尚未确认，请先取回原结果。')
        const body = { character_id: actor, return_id: returnId, request_id: crypto.randomUUID() }
        if (operation !== 'return') body.operation = operation
        save(id, body)
        return send(session, actor, id, body)
      })
    },
  }
}
