export const defaultDisguiseDraft = { height_inches: '0', build: 'same', outfit: 'traveler' }

export function parseDisguiseAppearance(draft) {
  if (!draft || String(draft.height_inches ?? '').trim() === '') return null
  const height = Number(draft.height_inches)
  if (!Number.isInteger(height) || Math.abs(height) > 12) return null
  return { height_inches: height, build: draft.build, outfit: draft.outfit === 'ai' ? null : draft.outfit }
}
