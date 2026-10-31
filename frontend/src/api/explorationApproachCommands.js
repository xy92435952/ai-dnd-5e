// Persist the exact clock/revision/target before sending; retries never replan
// into a new movement command after an uncertain response.
export function createExplorationApproachCommands(api, storage = () => sessionStorage) {
  const fallback = new Map(), running = new Set()
  const key = (session, actor, user) => `exploration-approach:${user}:${session}:${actor}`
  const read = id => {
    let raw
    try { raw = fallback.has(id) ? fallback.get(id) : storage().getItem(id) } catch { return null }
    if (!raw) return null
    try {
      const body = JSON.parse(raw)
      if (body.request_id && body.character_id && body.target?.id && ['walk', 'crawl'].includes(body.mode)) return raw
    } catch { /* A corrupt local draft must not block the server snapshot. */ }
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
    window.dispatchEvent(new Event('exploration-approach-change'))
  }
  const view = (session, actor, mode = 'walk', offset = 0) => api.get(`/game/sessions/${session}/approach/${actor}?mode=${mode}&offset=${offset}`)
  const send = async (session, actor, id, body) => {
    let result
    try { result = await api.post(`/game/sessions/${session}/approach`, body) }
    catch (error) {
      if (error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) save(id, null)
      throw error
    }
    const fresh = await view(session, actor, body.mode)
    save(id, null)
    return { result, view: fresh }
  }
  const exclusively = async (id, task) => {
    if (running.has(id)) throw new Error('正在确认这次移动，请稍候。')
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
    run: (session, actor, user, target, mode = 'walk', operation = 'approach') => {
      const id = key(session, actor, user)
      return exclusively(id, async () => {
        if (read(id)) throw new Error('上次移动尚未确认，请先取回原结果。')
        const fresh = await view(session, actor, mode)
        if (!fresh.available || operation === 'approach' && fresh.disabled_reason) throw new Error(fresh.disabled_reason || '场景位置尚未确认。')
        // The chosen target may be on another page; the server revalidates it
        // against the fresh revision before spending any time.
        const body = { target, mode, character_id: actor, request_id: crypto.randomUUID(),
          ...(operation === 'collect_part' ? { operation } : {}),
          expected_world_tick: fresh.world_tick, expected_session_revision: fresh.session_revision }
        save(id, body)
        return send(session, actor, id, body)
      })
    },
  }
}
