const NDJSON = 'application/x-ndjson'

export function createAdventureActionStream({ token, onUnauthorized }) {
  return async (command, { onStageCue, onNarrativeBeat }) => {
    if (typeof globalThis.fetch !== 'function' || typeof ReadableStream !== 'function') return null
    const requestToken = token()
    const headers = { Accept: NDJSON, 'Content-Type': 'application/json' }
    if (requestToken) headers.Authorization = `Bearer ${requestToken}`
    let response
    try {
      response = await globalThis.fetch('/api/game/action/stream', {
        method: 'POST', headers, body: JSON.stringify(command),
        signal: globalThis.AbortSignal?.timeout?.(120000),
      })
    } catch (error) {
      // Node's fetch cannot dispatch a relative URL. Browser connection failures
      // may follow a commit and must stay in normal action recovery.
      if (error.cause?.code === 'ERR_INVALID_URL') return null
      throw error
    }

    if (!response.ok) {
      const body = await response.json().catch(() => null)
      if ([405, 501].includes(response.status)
          || (response.status === 404 && (!body || body.detail === 'Not Found'))) return null
      if (response.status === 401) onUnauthorized(requestToken)
      const error = new Error(typeof body?.detail === 'string' ? body.detail : '请求内容无效，请刷新后重试')
      error.status = response.status
      throw error
    }
    const mediaType = response.headers.get('content-type') || ''
    if (mediaType.includes('text/html')) return null
    if (!mediaType.includes(NDJSON) || !response.body?.getReader) {
      throw new Error('行动流格式无效，原行动已保留。')
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    const handleLine = line => {
      if (!line.trim()) return
      const frame = JSON.parse(line)
      if (frame.type === 'stage_cue') onStageCue?.(frame)
      if (frame.type === 'narrative_beat') onNarrativeBeat?.(frame)
      if (frame.type === 'final' && frame.response && typeof frame.response === 'object') return frame.response
    }
    try {
      while (true) {
        const { value, done } = await reader.read()
        buffer += decoder.decode(value, { stream: !done })
        const lines = buffer.split('\n')
        buffer = lines.pop()
        for (const line of lines) {
          const final = handleLine(line)
          if (final) return final
        }
        if (done) {
          const final = handleLine(buffer)
          if (final) return final
          throw new Error('行动流已中断，原行动已保留。')
        }
      }
    } finally {
      await reader.cancel().catch(() => {})
      reader.releaseLock()
    }
  }
}
