import { describe, expect, it } from 'vitest'
import { formatConcentrationLabel } from '../combatConcentration'

describe('formatConcentrationLabel', () => {
  it('normalizes ready-spell prefixes without changing ordinary concentration', () => {
    expect(formatConcentrationLabel('Ready Spell: Magic Missile')).toBe('准备法术 Magic Missile')
    expect(formatConcentrationLabel('准备法术: Shield')).toBe('准备法术 Shield')
    expect(formatConcentrationLabel('Bless')).toBe('Bless')
    expect(formatConcentrationLabel('')).toBe('')
  })

  it('shows the spell being cast without its internal concentration instance', () => {
    expect(formatConcentrationLabel('长时施法: Mending (0123456789abcdef0123456789abcdef)')).toBe('施法中 · 修复术')
    expect(formatConcentrationLabel('长时施法: Other spell (0123456789abcdef0123456789abcdef)')).toBe('施法中 · Other spell')
    expect(formatConcentrationLabel('Ordinary spell (ancient)')).toBe('Ordinary spell (ancient)')
  })
})
