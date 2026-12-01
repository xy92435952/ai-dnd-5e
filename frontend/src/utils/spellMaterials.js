// Preview audited server requirements; absence of metadata is not a component waiver.
import { ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT } from './artificerInitiate'

export function spellMaterialReason(spell, caster, metamagic, resource) {
  if (caster?.spell_casting_block_reason) return caster.spell_casting_block_reason
  const subtle = metamagic === 'subtle'
  if ([ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT].includes(resource)) {
    const status = caster?.derived?.artificer_initiate_casting
    const key = subtle ? 'subtle_component_status' : 'component_status'
    return status && Object.hasOwn(status, key) ? status[key] || '' : '角色施法成分信息尚未载入，请刷新后重试'
  }
  const auditedId = spell?.component_definition?.spell_id
  if (subtle && !auditedId) return '无法确认此法术的成分，不能应用精妙法术'
  const componentId = subtle ? auditedId : spell?.material_component?.spell_id || auditedId
  if (!componentId) return ''
  if (!caster) return '角色施法成分信息尚未载入，请刷新后重试'
  if (subtle && Object.hasOwn(caster.spell_subtle_material_status || {}, componentId)) {
    return caster.spell_subtle_material_status[componentId] || ''
  }
  // A legacy snapshot's single ordinary failure cannot establish which other
  // components still block the cast. Only the server can clear that failure.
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
