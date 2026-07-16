import { describe, expect, it } from 'vitest'
import { formatConcentrationLabel } from '../combatConcentration'

describe('formatConcentrationLabel', () => {
  it('normalizes ready-spell prefixes without changing ordinary concentration', () => {
    expect(formatConcentrationLabel('Ready Spell: Magic Missile')).toBe('准备法术 Magic Missile')
    expect(formatConcentrationLabel('准备法术: Shield')).toBe('准备法术 Shield')
    expect(formatConcentrationLabel('Bless')).toBe('Bless')
    expect(formatConcentrationLabel('')).toBe('')
  })
})
