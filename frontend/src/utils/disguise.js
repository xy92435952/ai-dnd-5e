export const MASK_OF_MANY_FACES = 'mask_of_many_faces'

export function hasMaskOfManyFaces(character) {
  return character?.derived?.eldritch_invocations?.mask_of_many_faces === true
}

export const maxDisguiseAccessories = 8
export const defaultDisguiseDraft = {
  height_inches: '0', build: 'same', outfit: 'traveler', appearance_description: '',
  item_changes: [], illusory_accessories: [],
}

const validDescription = (value) => {
  const description = String(value || '').trim()
  return description && [...description].length <= 200 && !/[\p{Cc}\p{Zl}\p{Zp}]/u.test(description)
}

export function disguiseAppearanceError(draft, items = null) {
  const height = Number(draft?.height_inches)
  if (String(draft?.height_inches ?? '').trim() === '' || !Number.isInteger(height) || Math.abs(height) > 12) {
    return '外观高度变化须为 ±12 英寸内的整数'
  }
  if (draft.outfit === 'custom') {
    if (!validDescription(draft.appearance_description)) return '请填写 1 至 200 字的单行外观描述'
  }
  const changes = draft.item_changes || []
  if (items && changes.some(change => !items.some(item => item.item_id === change.item_id))) {
    return '所选随身物品已变化，请重新选择。'
  }
  if (changes.some(change => !validDescription(change.description))) return '请填写每件所选物品的外观描述。'
  const accessories = draft.illusory_accessories || []
  if (accessories.length > maxDisguiseAccessories || accessories.some(description => !validDescription(description))) {
    return '请为每件幻象配饰填写 1 至 200 字的单行描述。'
  }
  return ''
}

export function parseDisguiseAppearance(draft, items = null) {
  if (disguiseAppearanceError(draft, items)) return null
  return {
    height_inches: Number(draft.height_inches),
    build: draft.build,
    outfit: draft.outfit === 'ai' ? null : draft.outfit,
    ...(draft.outfit === 'custom' && { appearance_description: draft.appearance_description.trim() }),
    ...(draft.illusory_accessories?.length && { illusory_accessories: draft.illusory_accessories.map(text => text.trim()) }),
    ...(draft.item_changes?.length && { item_changes: draft.item_changes.map(change => ({
      ...change, description: change.description.trim(),
    })) }),
  }
}
