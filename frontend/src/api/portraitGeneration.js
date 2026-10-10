async function request(path = '', options = {}) {
  const token = localStorage.getItem('token')
  if (!token) throw new Error('请先登录')
  const response = await fetch(`/api/portrait-generation${path}`, { ...options,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' } })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : '立绘请求失败，请刷新生成状态')
  }
  return response.json()
}

export const portraitGenerationApi = {
  latest: (characterId, signal) => request(characterId ? `?character_id=${encodeURIComponent(characterId)}` : '', { signal }),
  start: body => request('', { method: 'POST', body: JSON.stringify(body) }),
  retry: id => request(`/${encodeURIComponent(id)}/retry`, { method: 'POST' }),
}
