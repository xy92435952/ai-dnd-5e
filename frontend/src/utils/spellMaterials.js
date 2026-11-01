// Preview audited server requirements; absence of metadata is not a component waiver.
export function spellMaterialReason(spell, caster) {
  if (caster?.spell_casting_block_reason) return caster.spell_casting_block_reason
  const material = spell?.material_component
  const componentId = material?.spell_id || spell?.component_definition?.spell_id
  if (!componentId) return ''
  if (!caster) return '角色施法成分信息尚未载入，请刷新后重试'
  if (Object.hasOwn(caster.spell_material_status || {}, componentId)) {
    return caster.spell_material_status[componentId] || ''
  }
  // Even a full inventory cannot reveal all current hand/grapple restrictions.
  // Do not accept half a component set or an undrawn focus from a stale snapshot.
  return '角色施法成分信息尚未载入，请刷新后重试'
}

export function spellMaterialSummary(spell) {
  const material = spell?.material_component
  if (!material) return ''
  return `材料：${material.label}（${material.consumed ? '每次施法消耗' : '不消耗'}）${
    !material.cost_gp && !material.consumed ? '；可用材料包或本职业可用法器替代' : ''}。`
}
