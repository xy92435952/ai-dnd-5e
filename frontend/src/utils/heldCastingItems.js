export const castingItemLabels = {
  'Arcane Focus': '奥术法器', '奥术法器': '奥术法器',
  'Holy Symbol': '圣徽', '圣徽': '圣徽',
  'Druidic Focus': '德鲁伊法器', '德鲁伊法器': '德鲁伊法器',
  'Yew Wand': '紫杉魔杖', '紫杉魔杖': '紫杉魔杖',
  'Musical Instrument': '乐器', '乐器': '乐器', 'Lute': '鲁特琴', '鲁特琴': '鲁特琴',
  'Component Pouch': '材料包', '材料包': '材料包',
  'Cured Leather': '鞣制皮革', '鞣制皮革': '鞣制皮革',
  'Diamond Dust (100 gp)': '钻石粉（100金币）',
}

export function getHeldCastingItems(character) {
  return (character?.equipment?.gear || []).map((item, index) => ({
    item, index, name: typeof item === 'string' ? item : item?.name,
  })).filter(({ item, name }) => castingItemLabels[name] || item?.held)
}
