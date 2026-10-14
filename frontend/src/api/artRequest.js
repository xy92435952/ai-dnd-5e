// These endpoints enqueue work or read its status; never replay a paid mutation.
export async function artRequest(path, { blob = false, signal, timeout = 20000, ...options } = {}) {
  const token = localStorage.getItem('token')
  if (!token) throw Object.assign(new Error('请先登录，再使用图片功能'), { status: 401 })
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (signal?.aborted) abort()
  signal?.addEventListener('abort', abort, { once: true })
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; controller.abort() }, timeout)
  try {
    const response = await fetch(path, { ...options, signal: controller.signal,
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...options.headers } })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      const message = response.status === 401 ? '登录已过期，请重新登录后查看图片状态'
        : typeof body.detail === 'string' ? body.detail : `图片请求失败（${response.status}），请重新读取状态`
      throw Object.assign(new Error(message), { status: response.status, retryable: response.status >= 500 })
    }
    return await (blob ? response.blob() : response.json())
  } catch (error) {
    if (signal?.aborted) throw error
    if (error.status) throw error
    const message = timedOut ? '连接等待超时，请重新读取状态'
      : '暂时无法连接游戏服务器，请检查网络后重新读取状态'
    throw Object.assign(new Error(message), { retryable: true })
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}
