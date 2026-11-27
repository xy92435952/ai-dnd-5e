import { describe, it, expect } from 'vitest'
import { spellMaterialReason, spellMaterialSummary } from '../spellMaterials'

const spell = { material_component: { spell_id: '5e_2014:spell:mage-armor', label: '鞣制皮革', items: ['Cured Leather', '鞣制皮革'],
  focus_classes: ['Wizard', 'Sorcerer'], cost_gp: 0, consumed: false } }

describe('server material previews', () => {
  it('shows a general armor restriction even when spell components are unknown', () => {
    const caster = { spell_casting_block_reason: '没有重甲熟练，不能施法', spell_material_status: {} }
    expect(spellMaterialReason({}, caster)).toContain('没有重甲熟练')
    expect(spellMaterialReason(spell, caster)).toContain('没有重甲熟练')
    expect(spellMaterialReason({}, { ...caster, spell_casting_block_reason: null })).toBe('')
  })
  it('uses server somatic and verbal checks without a material requirement', () => {
    const spell = { component_definition: { spell_id: '5e_2014:spell:magic-missile', components: ['V', 'S'] } }
    const caster = { spell_material_status: { '5e_2014:spell:magic-missile': '姿势成分需要一只空手' } }
    expect(spellMaterialReason(spell, caster)).toContain('空手')
    caster.spell_material_status['5e_2014:spell:magic-missile'] = null
    expect(spellMaterialReason(spell, caster)).toBe('')
    expect(spellMaterialReason(spell, { equipment: {} })).toContain('尚未载入')
  })
  it('uses only the server projection to clear a legacy verbal or somatic failure', () => {
    const id = spell.material_component.spell_id
    const audited = { ...spell, component_definition: { spell_id: id, components: ['V', 'S', 'M'] } }
    const verbal = '此法术需要言语成分，沉默时无法施放。'
    const legacy = { spell_material_status: { [id]: verbal } }
    expect(spellMaterialReason(audited, legacy, 'subtle')).toBe(verbal)
    expect(spellMaterialReason(audited, { spell_material_status: { [id]: null } }, 'subtle')).toBe('')
    expect(spellMaterialReason(audited, { ...legacy, spell_subtle_material_status: { other: null } }, 'subtle')).toBe(verbal)
    const projected = { ...legacy, spell_subtle_material_status: { [id]: '缺少施法材料：鞣制皮革' } }
    expect(spellMaterialReason(audited, projected, 'subtle')).toContain('鞣制皮革')
    projected.spell_subtle_material_status[id] = null
    expect(spellMaterialReason(audited, projected)).toBe(verbal)
    expect(spellMaterialReason(audited, projected, 'subtle')).toBe('')
    expect(spellMaterialReason(spell, projected, 'subtle')).toContain('无法确认此法术的成分')
  })
  it.each([
    ['Fighter', 'Component Pouch', true], ['Rogue', 'Arcane Focus', false],
    ['Wizard', 'Arcane Focus', true], ['法师', '奥术法器', true],
    ['术士', 'Arcane Focus', true], ['Fighter', '鞣制皮革', true],
    ['Wizard', { name: 'Component Pouch', quantity: 0 }, false],
    ['Wizard', { name: 'Component Pouch', quantity: '1' }, false],
    ['Wizard', { name: 'Component Pouch', quantity: true }, false],
    ['Wizard', { name: 'Component Pouch', quantity: null }, false],
    ['Wizard', { name: 'Component Pouch', quantity: 1 }, true],
  ])('does not guess eligibility from inventory without a server result', (char_class, item) => {
    const caster = { char_class, equipment: { gear: [item] } }
    const before = JSON.stringify(caster)
    expect(spellMaterialReason(spell, caster)).toContain('尚未载入')
    expect(JSON.stringify(caster)).toBe(before)
  })

  it('describes consumed materials and never treats gold or a focus as payment', () => {
    const priced = { material_component: { ...spell.material_component,
      label: '价值100金币的钻石粉', items: ['Diamond Dust (100 gp)'], cost_gp: 100, consumed: true } }
    expect(spellMaterialReason(priced, { char_class: 'Wizard', equipment: { gold: 9999, gear: ['Arcane Focus'] } })).toContain('尚未载入')
    expect(spellMaterialReason(priced, { spell_material_status: {
      [spell.material_component.spell_id]: '缺少钻石粉；金币、材料包与法器不能替代',
    } })).toContain('不能替代')
    expect(spellMaterialSummary(priced)).toContain('每次施法消耗')
    expect(spellMaterialSummary(spell)).toContain('不消耗')
  })

  it('does not invent requirements for unaudited definitions', () => {
    expect(spellMaterialReason({}, {})).toBe('')
    expect(spellMaterialSummary({})).toBe('')
    expect(spellMaterialReason(spell, null)).toContain('尚未载入')
    expect(spellMaterialReason(spell, {})).toContain('尚未载入')
    expect(spellMaterialReason(spell, { spell_material_status: { '5e_2014:spell:mage-armor': null } })).toBe('')
    expect(spellMaterialReason(spell, { spell_material_status: { '5e_2014:spell:mage-armor': '缺少材料包' } })).toBe('缺少材料包')
  })
})
