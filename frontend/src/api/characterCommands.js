// Persist the original intent before sending it. A retry never re-reads a turn
// token or an inventory index, and a receipt is followed by a fresh character read.
export function createCharacterCommands(api, storage = () => sessionStorage) {
  const running = new Set()
  const key = id => `character-command:${id}`
  const pending = id => storage().getItem(key(id))
  const notify = () => window.dispatchEvent(new Event('character-command-change'))
  const save = (id, command) => {
    storage().setItem(key(id), JSON.stringify(command))
    notify()
  }
  const clear = id => { storage().removeItem(key(id)); notify() }

  const send = async (id, command) => {
    let result
    try {
      result = await api[command.method](`/characters/${id}/${command.path}`, command.body)
    } catch (error) {
      // A validation/authorization rejection cannot have applied an effect.
      if (error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) clear(id)
      throw error
    }
    const character = await api.get(`/characters/${id}`)
    clear(id)
    // Historical receipt fields are for the log. They must not overwrite current
    // HP, inventory or turn state after somebody else has already acted.
    return { ...result, character_snapshot: character, turn_state: undefined }
  }

  const exclusively = async (id, work) => {
    if (running.has(id)) throw new Error('角色操作正在确认，请稍候')
    running.add(id)
    try { return await work() } finally { running.delete(id) }
  }

  return {
    pending,
    recover: id => exclusively(id, async () => {
      const saved = pending(id)
      if (!saved) return { character_snapshot: await api.get(`/characters/${id}`) }
      return send(id, JSON.parse(saved))
    }),
    run: (id, method, path, intent) => exclusively(id, async () => {
      if (pending(id)) throw new Error('上一次角色操作的结果尚未确认，请先确认待处理操作')
      const character = await api.get(`/characters/${id}`)
      const context = character.command_context || {}
      const { expected_session_revision, combat_id, expected_turn_token } = context
      const command = { method, path, body: {
        ...(path === 'level-up' ? {} : { expected_session_revision, combat_id, expected_turn_token }),
        ...intent, request_id: crypto.randomUUID(),
      } }
      // Upgrades have a private character ledger even before joining a campaign.
      if (!character.session_id && path !== 'level-up') {
        const result = await api[method](`/characters/${id}/${path}`, command.body)
        return { ...result, character_snapshot: await api.get(`/characters/${id}`) }
      }
      save(id, command)
      return send(id, command)
    }),
  }
}
