export const MASK_OF_MANY_FACES = 'mask_of_many_faces'

export function hasMaskOfManyFaces(character) {
  return character?.derived?.eldritch_invocations?.mask_of_many_faces === true
}

export const defaultDisguiseDraft = { height_inches: '0', build: 'same', outfit: 'traveler', appearance_description: '' }

export function disguiseAppearanceError(draft) {
  const height = Number(draft?.height_inches)
  if (String(draft?.height_inches ?? '').trim() === '' || !Number.isInteger(height) || Math.abs(height) > 12) {
    return '外观高度变化须为 ±12 英寸内的整数'
  }
  if (draft.outfit === 'custom') {
    const description = String(draft.appearance_description || '').trim()
    if (!description || [...description].length > 200 || /[\p{Cc}\p{Zl}\p{Zp}]/u.test(description)) {
      return '请填写 1 至 200 字的单行外观描述'
    }
  }
  return ''
}

export function parseDisguiseAppearance(draft) {
  if (disguiseAppearanceError(draft)) return null
  return {
    height_inches: Number(draft.height_inches),
    build: draft.build,
    outfit: draft.outfit === 'ai' ? null : draft.outfit,
    ...(draft.outfit === 'custom' && { appearance_description: draft.appearance_description.trim() }),
  }
}
