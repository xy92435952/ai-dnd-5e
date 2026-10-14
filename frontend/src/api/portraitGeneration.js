import { artRequest } from './artRequest'
const request = (path = '', options) => artRequest(`/api/portrait-generation${path}`, options)

export const portraitGenerationApi = {
  latest: (characterId, signal) => request(characterId ? `?character_id=${encodeURIComponent(characterId)}` : '', { signal }),
  start: body => request('', { method: 'POST', body: JSON.stringify(body) }),
  retry: id => request(`/${encodeURIComponent(id)}/retry`, { method: 'POST' }),
}
