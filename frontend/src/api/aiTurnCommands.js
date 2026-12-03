// Keep the original AI turn until its response and an authoritative snapshot arrive.
export const AI_TURN_CHANGE = 'ai-turn-command-change'
export const subscribeAiTurn = callback => {
  window.addEventListener(AI_TURN_CHANGE, callback)
  window.addEventListener('storage', callback)
  return () => {
    window.removeEventListener(AI_TURN_CHANGE, callback)
    window.removeEventListener('storage', callback)
  }
}

export function createAiTurnCommands(storage = () => sessionStorage) {
  const memory = new Map(), running = new Set()
  const key = (session, user) => `ai-turn-command:${user}:${session}`
  const read = id => {
    try { return memory.has(id) ? memory.get(id) : storage().getItem(id) }
    catch { return memory.get(id) || null }
  }
  const save = (id, body) => {
    const raw = body ? JSON.stringify(body) : null
    try { if (raw) storage().setItem(id, raw); else storage().removeItem(id); memory.delete(id) }
    catch { memory.set(id, raw) }
    window.dispatchEvent(new Event(AI_TURN_CHANGE))
  }
  const definitive = error => error?.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)
  const exclusive = async (session, user, task) => {
    if (!session || !user) throw new Error('登录信息尚未同步，请刷新后继续。')
    const id = key(session, user)
    if (running.has(id)) throw new Error('正在确认这次AI行动，请稍候。')
    running.add(id)
    try { return await task(id) } finally { running.delete(id) }
  }
  const confirmAiTurn = async (id, body, send, refresh, recovering) => {
    let result, rejection
    try { result = await send(body) }
    catch (error) {
      if (!definitive(error)) throw error
      if (!recovering) { save(id, null); throw error }
      rejection = error
    }
    // A rejected/superseded snapshot is not proof of completion. Every refresh
    // failure retains the request, even 403/404 after a successful POST.
    const snapshot = await refresh()
    if (!snapshot) throw new Error('尚未确认最新进度，请再次确认原AI行动。')
    save(id, null)
    return { result, snapshot, notice: rejection
      ? `服务器未重做行动：${rejection.message} 已读取最新进度，请按当前战场继续。`
      : '已确认上次AI行动，最新进度已同步。' }
  }
  return {
    pending: (session, user) => session && user ? read(key(session, user)) : null,
    run: (session, user, body, send, refresh) => exclusive(session, user, async id => {
      if (read(id)) throw new Error('上次AI行动尚未确认，请先取回原结果。')
      if (!body.combat_id || !body.expected_turn_token) throw new Error('战斗尚未同步，请刷新后继续。')
      save(id, body)
      return confirmAiTurn(id, body, send, refresh, false)
    }),
    recover: (session, user, send, refresh) => exclusive(session, user, async id => {
      const raw = read(id)
      if (!raw) return null
      let body
      try {
        body = JSON.parse(raw)
        if (typeof body.combat_id !== 'string' || !body.combat_id ||
            typeof body.expected_turn_token !== 'string' || !body.expected_turn_token ||
            Object.keys(body).some(name => !['combat_id', 'expected_turn_token'].includes(name))) throw new Error('invalid')
      } catch {
        const snapshot = await refresh()
        if (!snapshot) throw new Error('本地请求无法读取，且最新进度尚未同步。请重新连接。')
        save(id, null)
        return { snapshot, notice: '本地请求无法读取，已同步最新进度；没有重新发送AI行动。' }
      }
      return confirmAiTurn(id, body, send, refresh, true)
    }),
  }
}

export const aiTurnCommands = createAiTurnCommands()
