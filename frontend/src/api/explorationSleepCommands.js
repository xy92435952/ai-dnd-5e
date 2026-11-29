// Retain one exact command across an uncertain response or Counterspell.
export function createExplorationAreaCommands(api, storage = () => sessionStorage, spell = 'sleep') {
  const drafts = new Map()
  const running = new Set()
  const key = (session, actor, user) => ['exploration-' + spell, user, session, actor].join(':')
  const path = session => '/game/sessions/' + session + '/' + spell
  const read = id => {
    try { return drafts.has(id) ? drafts.get(id) : storage().getItem(id) } catch { return null }
  }
  const save = (id, command) => {
    const raw = command ? JSON.stringify(command) : null
    try {
      if (raw) storage().setItem(id, raw)
      else storage().removeItem(id)
      drafts.delete(id)
    } catch { drafts.set(id, raw) }
  }
  const send = async (session, id, command) => {
    if (running.has(id)) throw new Error('正在确认这次施法，请稍候。')
    running.add(id)
    try {
      const result = await api.post(path(session), command)
      if (result.status !== 'pending_counterspell') save(id, null)
      return result
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) save(id, null)
      throw error
    } finally {
      running.delete(id)
    }
  }
  return {
    view: (session, actor, point) => api.get(path(session) + '/' + actor + (point ? '?' + new URLSearchParams(point) : '')),
    pending: (session, actor, user) => Boolean(read(key(session, actor, user))),
    cast(session, actor, user, command) {
      const id = key(session, actor, user)
      if (read(id)) throw new Error('上次施法尚未确认，请先取回原结果。')
      const body = { ...command, character_id: actor, request_id: crypto.randomUUID() }
      save(id, body)
      return send(session, id, body)
    },
    recover(session, actor, user) {
      const id = key(session, actor, user)
      const raw = read(id)
      if (!raw) throw new Error('没有待恢复的探索施法。')
      let body
      try {
        body = JSON.parse(raw)
        if (body?.character_id !== actor || !body.request_id) throw new Error('invalid draft')
      } catch {
        save(id, null)
        throw new Error('本地施法记录已损坏，请刷新场景。')
      }
      return send(session, id, body)
    },
  }
}
