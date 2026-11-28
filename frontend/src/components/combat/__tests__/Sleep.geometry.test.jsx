import { describe, expect, it } from 'vitest'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'

const spell = { name: '睡眠', name_en: 'Sleep', type: 'utility', level: 1, aoe: true, radius: 4,
  hp_pool_dice: '5d8' }

describe('Sleep area', () => {
  it('clips a solid wall and previews only occupants within the twenty-foot sphere', () => {
    const combat = {
      entity_positions: {
        caster: { x: 2, y: 5 }, edge: { x: 8, y: 9, z: 10 }, high: { x: 8, y: 5, z: 30 },
        overEdge: { x: 8, y: 9, z: 15 }, above: { x: 8, y: 5, z: 31 }, behind: { x: 10, y: 5, z: 10 },
      },
      grid_data: { '9_5': 'wall', '3_5': { terrain: 'floor', blocks_sight: true } },
      entities: Object.fromEntries(['caster', 'edge', 'high', 'overEdge', 'above', 'behind']
        .map(id => [id, { id, hp_current: 3 }])),
    }
    const aim = '12_5_10'
    const preview = buildAoeCells({ aoePreview: buildSpellAoePreview(spell), aoeHover: aim,
      origin: combat.entity_positions.caster, gridData: combat.grid_data })
    expect(preview.center).toBe('8_5')
    expect(preview.ring.has('8_9')).toBe(true)
    expect(preview.ring.has('10_5')).toBe(false)
    expect(collectSpellCastTargetIds({ spell, combat, playerId: 'caster', aoeHover: aim })).toEqual(['edge', 'high'])
  })
})
