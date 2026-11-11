import { expect, it } from 'vitest'
import { applyActionResultEntityStates } from '../combat'
import { isFireBolt } from '../fireBolt'

it('recognizes the existing catalog Chinese name without requiring an English alias', () => {
  expect(isFireBolt({ name: '火焰射线' })).toBe(true)
  expect(isFireBolt({ name: '射线', name_en: 'Scorching Ray' })).toBe(false)
})

it('applies public object damage and ignition without creating a creature or changing its position', () => {
  const crate = { id: 'crate', name: '木箱', target_kind: 'object', hp_current: 10, hp_max: 10,
    burning: false, destroyed: false, position: { x: 4, y: 1 } }
  const original = { entities: { caster: { id: 'caster', hp_current: 30 } },
    entity_positions: { caster: { x: 1, y: 1 } }, objects: [crate] }
  const receipt = { target_state: { id: 'crate', target_id: 'crate', name: '木箱', target_kind: 'object',
    hp_before: 10, hp_current: 4, new_hp: 4, hp_max: 10, damage: 6, damage_type: 'fire',
    burning: true, ignited: true, destroyed: false } }
  const updated = applyActionResultEntityStates(original, receipt)
  expect(updated.objects).toEqual([{ ...crate, hp_current: 4, burning: true }])
  expect(updated.entities).toBe(original.entities)
  expect(updated.entity_positions).toBe(original.entity_positions)
  expect(original.objects).toEqual([crate])
  expect(applyActionResultEntityStates(updated, receipt)).toEqual(updated)
  expect(applyActionResultEntityStates(updated, { target_state: {
    ...receipt.target_state, target_id: 'unknown-object', id: 'unknown-object',
  } })).toBe(updated)
})
