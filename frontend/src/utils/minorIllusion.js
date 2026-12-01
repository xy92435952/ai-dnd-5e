export const minorIllusionOptions = {
  image: { chest: '木箱', chair: '木椅', footprints: '足迹' },
  sound: { bell: '铃声', footsteps: '脚步声', rustle: '轻微窸窣声' },
}

export const minorIllusionDescriptionLimit = 200

export function validMinorIllusionDescription(value) {
  const text = typeof value === 'string' ? value.trim() : ''
  return Boolean(text && text.length <= minorIllusionDescriptionLimit && !/[\p{Cc}\p{Zl}\p{Zp}]/u.test(text))
}

export function minorIllusionPointError(placement) {
  if (!placement || !Object.hasOwn(minorIllusionOptions, placement.mode)
      || (placement.option_id !== 'custom' && !Object.hasOwn(minorIllusionOptions[placement.mode], placement.option_id))) {
    return '请选择幻象形式和表现'
  }
  if (placement.option_id === 'custom' && !validMinorIllusionDescription(placement.illusion_description)) {
    return '请输入一行有效的幻象描述'
  }
  const { point } = placement
  if (!point || !Number.isInteger(point.x) || point.x < 0 || point.x >= 20
      || !Number.isInteger(point.y) || point.y < 0 || point.y >= 12
      || !Number.isFinite(point.z) || point.z < 0 || point.z > 10000) {
    return '请选择战场内有效的幻象落点'
  }
  return ''
}

export function minorIllusionPlacementError(placement, origin) {
  const pointError = minorIllusionPointError(placement)
  if (pointError) return pointError
  const { point } = placement
  if (!origin || !Number.isInteger(origin.x) || !Number.isInteger(origin.y)) return '当前角色缺少可信的战场位置'
  if (Math.max(5 * Math.abs(point.x - origin.x), 5 * Math.abs(point.y - origin.y), Math.abs(point.z - (origin.z ?? 0))) > 30) {
    return '次级幻象的落点须在30尺内'
  }
  return ''
}
