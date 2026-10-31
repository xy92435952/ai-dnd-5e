// Preview audited server requirements; absence of metadata is not a component waiver.
export function spellMaterialReason(spell, caster) {
  const material = spell?.material_component
  const componentId = material?.spell_id || spell?.component_definition?.spell_id
  if (!componentId) return ''
  if (!caster) return '角色施法成分信息尚未载入，请刷新后重试'
  if (Object.hasOwn(caster.spell_material_status || {}, componentId)) {
    return caster.spell_material_status[componentId] || ''
  }
  // Private inventory and other creatures' grapples are not available here.
  // Do not guess S/V eligibility from a partial client snapshot.
  if (!material) return '角色施法成分信息尚未载入，请刷新后重试'
  if (!Object.hasOwn(caster, 'equipment')) return '角色材料信息尚未载入，请刷新后重试'
  const gear = caster.equipment?.gear ?? []
  if (!Array.isArray(gear)) return '背包材料记录无法识别，请先检查角色装备'
  const acceptable = [...material.items]
  const cls = ({ 法师: 'Wizard', 术士: 'Sorcerer' })[caster.char_class] || caster.char_class
  const focusEligible = material.focus_classes.includes(cls)
  if (!material.cost_gp && !material.consumed) {
    acceptable.push('Component Pouch', '材料包')
    if (focusEligible) acceptable.push('Arcane Focus', '奥术法器')
  }
  const found = gear.some(item => {
    if (typeof item === 'string') return acceptable.includes(item)
    const quantity = item && Object.hasOwn(item, 'quantity') ? item.quantity : 1
    return Number.isInteger(quantity) && quantity > 0 && acceptable.includes(item?.name)
  })
  if (found) return ''
  return `缺少施法材料：${material.label}；${material.cost_gp || material.consumed
    ? '金币、材料包与法器不能替代'
    : `可使用材料包替代${focusEligible ? '，也可使用奥术法器' : ''}`}。`
}

export function spellMaterialSummary(spell) {
  const material = spell?.material_component
  if (!material) return ''
  return `材料：${material.label}（${material.consumed ? '每次施法消耗' : '不消耗'}）${
    !material.cost_gp && !material.consumed ? '；可用材料包或本职业可用法器替代' : ''}。`
}
