import { describe, expect, it } from 'vitest'
import { banishmentActionReason, banishmentStatus, isBanished } from '../banishment'

describe('banishment after combat', () => {
  it.each(['active', 'return_pending', 'departed'])('blocks local actions with a recovery explanation for %s', status => {
    const entity = { class_resources: { [status === 'departed' ? 'world_presence' : 'banishment']: { status } } }
    expect(isBanished(entity)).toBe(true)
    expect(banishmentStatus(entity).status).toBe(status)
    expect(banishmentActionReason(entity)).toContain('切换至在场队员')
    expect(banishmentActionReason(entity)).toContain('角色卡和存档仍然保留')
  })
  it('permits local actions again once the authoritative absence has ended', () => {
    expect(isBanished({ class_resources: {} })).toBe(false)
    expect(banishmentActionReason({})).toBe('')
  })
})
