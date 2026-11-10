export const chromaticOrbElements = [
  ['acid', '酸'], ['cold', '冷'], ['fire', '火'],
  ['lightning', '闪电'], ['poison', '毒'], ['thunder', '雷鸣'],
]

export function isChromaticOrb(spell) {
  return ['Chromatic Orb', '繁彩球'].includes(spell?.name_en || spell?.name)
}

export function chromaticOrbChoiceError(spell, damageType) {
  if (!isChromaticOrb(spell)) return damageType ? '此法术不能选择繁彩球的伤害类型' : ''
  return chromaticOrbElements.some(([value]) => value === damageType) ? '' : '请先选择繁彩球的伤害类型'
}
