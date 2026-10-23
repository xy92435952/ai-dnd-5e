import { expect, it } from 'vitest'
import { spellRayCount, spellRayTargets, spellRayDisabledReason } from '../spellRays'

const spell = { name_en: 'Scorching Ray', type: 'damage', level: 2 }
it('adds one ray per slot level with a bounded count and preserves allocation order', () => {
  expect(spellRayCount(spell, 2)).toBe(3)
  expect(spellRayCount(spell, 3)).toBe(4)
  expect(spellRayCount(spell, 9)).toBe(10)
  expect(spellRayCount({ name_en: 'Fire Bolt' }, 0)).toBe(0)
  expect(spellRayTargets(spell, 3, ['a', 'b', 'a'], 'b')).toEqual(['a', 'b', 'a', 'b'])
})
it('keeps an explicit empty selection and checks every target', () => {
  const targets = spellRayTargets(spell, 2, ['a', '', 'b'], 'a')
  expect(targets).toEqual(['a', '', 'b'])
  expect(spellRayDisabledReason({ spell, combat: { entities: { a: {hp_current: 10} } } }, targets)).toContain('第 2 束')
})
