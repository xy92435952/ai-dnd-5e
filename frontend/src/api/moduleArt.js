// Private images use authenticated requests, never bearer tokens in image URLs.
import { artRequest } from './artRequest'
const request = (path, options) => artRequest(`/api/module-art${path}`, options)

export const moduleArtApi = {
  capabilities: () => request('/capabilities'),
  get: (id, signal) => request(`/modules/${encodeURIComponent(id)}`, { signal }),
  start: (id, maxImages) => request(`/modules/${encodeURIComponent(id)}`, {
    method: 'POST', body: JSON.stringify({ max_images: maxImages }) }),
  cancel: id => request(`/modules/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  resume: id => request(`/modules/${encodeURIComponent(id)}/resume`, { method: 'POST' }),
  retry: id => request(`/assets/${encodeURIComponent(id)}/retry`, { method: 'POST' }),
  editBrief: (id, description, expectedRevision) => request(`/assets/${encodeURIComponent(id)}/brief`, {
    method: 'PATCH', body: JSON.stringify({ description, expected_revision: expectedRevision }) }),
  session: (id, signal) => request(`/sessions/${encodeURIComponent(id)}`, { signal }),
  image: (id, sessionId, signal) => request(`/assets/${encodeURIComponent(id)}${sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''}`, { blob: true, signal, timeout: 60000 }),
}
