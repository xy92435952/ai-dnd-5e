// Site review is a host operation. Keep its exact attestation across lost replies.
export function createWorldBanishmentSiteCommands(api, storage = () => sessionStorage) {
  const memory = new Map(), running = new Set()
  const key = (session, user) => `world-return-site:${user}:${session}`
  const read = id => {
    try { return memory.has(id) ? memory.get(id) : storage().getItem(id) } catch { return memory.get(id) || null }
  }
  const save = (id, value) => {
    const raw = value ? JSON.stringify(value) : null
    try { if (raw) storage().setItem(id, raw); else storage().removeItem(id); memory.delete(id) }
    catch { memory.set(id, raw) }
    window.dispatchEvent(new Event('world-banishment-site-change'))
  }
  const send = async (session, id, body, refresh) => {
    let result
    try {
      result = await api.post(`/game/sessions/${session}/banishment-return-site`, body)
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) save(id, null)
      throw error
    }
    // A successful POST followed by any failed snapshot retains the intent.
    if (refresh) await refresh()
    save(id, null)
    return result
  }
  const exclusive = async (id, task) => {
    if (running.has(id)) throw new Error('正在确认这次现场复核，请稍候。')
    running.add(id)
    try { return await task() } finally { running.delete(id) }
  }
  return {
    view: (session, identity) => api.get(`/game/sessions/${session}/banishment-return-site/${encodeURIComponent(identity)}`),
    pending: (session, user) => read(key(session, user)),
    run: (session, user, view, occupants, refresh, allowPrivateRuling = false, allowLegacyRepair = false, frameTranslation = null) => {
      const id = key(session, user)
      return exclusive(id, async () => {
        if (read(id)) throw new Error('上次现场复核尚未确认，请先取回原结果。')
        const body = { return_id: view.return_id, token: view.token, occupants, request_id: crypto.randomUUID(),
          ...(allowPrivateRuling ? { allow_private_ruling: true } : {}),
          ...(allowLegacyRepair ? { allow_legacy_repair: true } : {}),
          ...(frameTranslation ? { frame_translation: frameTranslation } : {}) }
        save(id, body)
        return send(session, id, body, refresh)
      })
    },
    recover: (session, user, refresh) => {
      const id = key(session, user)
      return exclusive(id, async () => {
        const raw = read(id)
        if (!raw) return null
        let body
        try {
          body = JSON.parse(raw)
          if (!body.request_id || !body.return_id || !body.token || !Array.isArray(body.occupants)) throw new Error('invalid')
        } catch { save(id, null); throw new Error('本地复核记录无法读取，请刷新现场状态；不会自动重做。') }
        return send(session, id, body, refresh)
      })
    },
  }
}
