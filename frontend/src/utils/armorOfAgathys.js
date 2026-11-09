// Match only the names handled by the admitted backend Agathys executor.
// A range of zero alone does not establish self targeting for other spells.
export function isArmorOfAgathys(spell) {
  return [spell?.name, spell?.name_en].some(name =>
    ['寒甲', 'armor of agathys'].includes(String(name || '').trim().toLowerCase()))
}
