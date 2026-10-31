export const castingItemLabels = {
  'Arcane Focus': '奥术法器', '奥术法器': '奥术法器',
  'Component Pouch': '材料包', '材料包': '材料包',
  'Cured Leather': '鞣制皮革', '鞣制皮革': '鞣制皮革',
  'Diamond Dust (100 gp)': '钻石粉（100金币）',
}

export function getHeldCastingItems(character) {
  return (character?.equipment?.gear || []).map((item, index) => ({
    item, index, name: typeof item === 'string' ? item : item?.name,
  })).filter(({ item, name }) => castingItemLabels[name] || item?.held)
}
