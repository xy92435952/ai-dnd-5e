import { describe, it, expect } from 'vitest'
import { buildLongJumpPreview } from '../jumpRules'

const base = { profile: { standing_long_jump_feet: 9, running_long_jump_feet: 22 },
  from: { x: 1, y: 1 }, to: { x: 7, y: 1 }, mode: 'running', turnState: { movement_max: 6, movement_used: 0 } }

describe('long jump previews', () => {
  it('includes ten feet of approach and ignores airborne difficult terrain', () => {
    const result = buildLongJumpPreview({ ...base, terrainDetails: { '4_1': { terrain: 'difficult' }, '7_1': { terrain: 'difficult' } } })
    expect(result.totalCost).toBe(6)
    expect(result.jumpDistance).toBe(20)
    expect(result.blockedReason).toBe('')
    expect(result.notice).toContain('DC10杂技')
  })
  it('charges approach terrain and standing up against remaining movement', () => {
    expect(buildLongJumpPreview({ ...base, gridData: { '2_1': 'difficult' } }).blockedReason).toContain('7格')
    expect(buildLongJumpPreview({ ...base, reservedMovementCost: 3 }).blockedReason).toContain('9格')
  })
  it('does not use running distance for a standing jump or omit the approach', () => {
    expect(buildLongJumpPreview({ ...base, mode: 'standing', to: { x: 3, y: 1 } }).blockedReason).toContain('9尺上限')
    expect(buildLongJumpPreview({ ...base, to: { x: 3, y: 1 } }).blockedReason).toContain('10尺')
  })
  it('warns for approaches and landings on a gap while excluding airborne cells', () => {
    for (const cell of ['2_1', '7_1']) {
      const contact = buildLongJumpPreview({ ...base, gridData: { [cell]: 'drop' } })
      expect(contact.notice).toContain('接触落差')
    }
    const crossing = buildLongJumpPreview({ ...base, terrainDetails: { '4_1': { terrain: 'drop' } } })
    expect(crossing.notice).not.toContain('接触落差')
    expect(crossing.groundContacts.map(point => point.cell)).toEqual(['2_1', '3_1', '7_1'])
  })
  it('warns about run-up hazards while allowing the server to settle each ground square', () => {
    const result = buildLongJumpPreview({ ...base, gridData: { '2_1': 'hazard' } })
    expect(result.blockedReason).toBe('')
    expect(result.notice).toContain('逐格承受影响')
  })
})
