// Cache binary data only. Each Three scene owns a separate disposable model.
// Validate access on every reuse, including after a character leaves the party.
const MAX_BYTES = 24 * 1024 * 1024
const base = '/characters/miniatures'

export function createMiniatureApi(api, token = () => localStorage.getItem('token')) {
  const cache = new Map()
  let identity
  let bytes = 0

  function forget(id) {
    bytes -= cache.get(id)?.byteLength || 0
    cache.delete(id)
  }

  async function miniatureBytes(id, signal) {
    signal?.throwIfAborted()
    const user = token()
    if (identity !== user) {
      cache.clear()
      identity = user
      bytes = 0
    }
    const cached = cache.get(id)
    try {
      const data = await api.get(`${base}/${encodeURIComponent(id)}`, {
        responseType: 'arraybuffer', signal, timeout: 30000,
        ...(cached && {
          headers: { 'If-None-Match': `"${id}"` },
          validateStatus: status => status === 200 || status === 304,
        }),
      })
      signal?.throwIfAborted()
      if (token() !== user) throw new Error('账号已切换')
      const buffer = data?.byteLength ? data : cached
      if (!buffer?.byteLength || buffer.byteLength > 8 * 1024 * 1024) throw new Error('模型文件无效')
      forget(id)
      while (cache.size >= 8 || bytes + buffer.byteLength > MAX_BYTES) forget(cache.keys().next().value)
      cache.set(id, buffer)
      bytes += buffer.byteLength
      return buffer.slice(0)
    } catch (error) {
      if (identity === user && !signal?.aborted) forget(id)
      throw error
    }
  }

  return {
    miniatureBytes,
    miniatureLibrary: signal => api.get(`${base}/library`, { signal, timeout: 20000 }),
    uploadMiniature(file, signal) {
      const data = new FormData()
      data.append('file', file)
      return api.post(`${base}/upload`, data, { signal, timeout: 60000 })
    },
    async deleteMiniature(id, signal) {
      await api.delete(`${base}/${encodeURIComponent(id)}`, { signal })
      forget(id)
    },
  }
}
