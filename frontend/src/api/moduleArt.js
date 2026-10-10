// Private images use authenticated requests, never bearer tokens in image URLs.
async function request(path, { blob = false, ...options } = {}) {
  const token = localStorage.getItem('token')
  if (!token) throw new Error('请先登录')
  const response = await fetch(`/api/module-art${path}`, { ...options,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...options.headers } })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : '配图请求失败，请稍后重试')
  }
  return blob ? response.blob() : response.json()
}

export const moduleArtApi = {
  capabilities: () => request('/capabilities'),
  get: id => request(`/modules/${encodeURIComponent(id)}`),
  start: (id, maxImages) => request(`/modules/${encodeURIComponent(id)}`, {
    method: 'POST', body: JSON.stringify({ max_images: maxImages }) }),
  cancel: id => request(`/modules/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  resume: id => request(`/modules/${encodeURIComponent(id)}/resume`, { method: 'POST' }),
  retry: id => request(`/assets/${encodeURIComponent(id)}/retry`, { method: 'POST' }),
  session: (id, signal) => request(`/sessions/${encodeURIComponent(id)}`, { signal }),
  image: (id, sessionId, signal) => request(`/assets/${encodeURIComponent(id)}${sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''}`, { blob: true, signal }),
}
