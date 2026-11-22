import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import CombatStage from '../CombatStage'
import { buildGridTerrainSets } from '../../../utils/combat'
import { buildDifficultTerrainMovePreview } from '../../../utils/movementCost'
import { buildLongJumpPreview } from '../../../utils/jumpRules'

const overlay = { effect: 'ice_storm', cells: ['5_5', '6_5'], min_z: 0, max_z: 40, expires_on: 'caster_turn_end' }

describe('Ice Storm effective terrain', () => {
  it('uses public terrain in actual board movement, preserves height, and releases the budget when the layer expires', () => {
    const onMoveTo = vi.fn()
    const props = (grid, z) => ({ viewWidth: 2, viewHeight: 1, cam: { x0: 4, y0: 5 },
      ...buildGridTerrainSets(grid), threatCells: new Set(), aoeCells: { center: null, ring: new Set() },
      tacticalContext: { hasContext: false }, entities: { hero: { id: 'hero', name: 'Hero', hp_current: 100 } },
      entityPositions: { hero: { x: 4, y: 5, z } }, playerId: 'hero', currentTurnCharacterId: 'hero',
      turnState: { movement_used: 0, movement_max: 1 }, floats: [], moveMode: true, onMoveTo })
    const grid = { _terrain_overlays: [overlay] }
    const { container, rerender } = render(<CombatStage {...props(grid, 40)} />)
    expect(screen.getByRole('listitem', { name: '困难地形：2 格' })).toBeInTheDocument()
    expect(screen.queryByRole('listitem', { name: /危险：/ })).not.toBeInTheDocument()
    expect(container.querySelector('[data-grid-key="5_5"]')).toHaveAttribute('aria-disabled', 'true')
    expect(container.querySelector('[data-grid-key="5_5"]')).toHaveAttribute('title', expect.stringContaining('需要 2 格'))
    rerender(<CombatStage {...props({ ...grid, '8_5': 'hazard' }, 40)} />)
    expect(screen.getByRole('listitem', { name: '危险：1 格' })).toBeInTheDocument()
    expect(screen.getByRole('listitem', { name: '困难地形：2 格' })).toBeInTheDocument()
    rerender(<CombatStage {...props(grid, 45)} />)
    expect(container.querySelector('[data-grid-key="5_5"]')).not.toHaveAttribute('aria-disabled', 'true')
    rerender(<CombatStage {...props({}, 0)} />)
    expect(screen.queryByRole('listitem', { name: /困难地形：/ })).not.toBeInTheDocument()
    fireEvent.click(container.querySelector('[data-grid-key="5_5"]'))
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledWith(5, 5)
  })

  it('keeps hazard and wall facts while charging the union only once and allowing Mobile Dash', () => {
    const grid = { '5_5': { terrain: 'hazard', label: 'Spikes', damage_dice: '1d4' }, '6_5': 'difficult', '7_5': 'wall',
      _terrain_overlays: [overlay, overlay] }
    const before = structuredClone(grid)
    const projected = buildGridTerrainSets(grid)
    expect(projected.terrainDetails['5_5']).toMatchObject({ terrain: 'hazard', label: 'Spikes', damageDice: '1d4' })
    expect(projected.walls.has('7_5')).toBe(true)
    const args = { gridData: grid, terrainDetails: projected.terrainDetails,
      actorPosition: { x: 4, y: 5 }, destination: { x: 6, y: 5 }, turnState: { movement_max: 3 } }
    expect(buildDifficultTerrainMovePreview(args)).toMatchObject({ movementCost: 4, difficultExtra: 2 })
    expect(buildDifficultTerrainMovePreview({ ...args, turnState: { movement_max: 3, mobile_ignores_difficult_terrain: true } }))
      .toMatchObject({ movementCost: 2, difficultExtra: 0, blockedReason: '' })
    expect(grid).toEqual(before)
  })

  it('uses the same saved area for jump approach and the actual landing warning', () => {
    const grid = { _terrain_overlays: [{ ...overlay, cells: ['1_0', '2_0', '3_0', '4_0'] }] }
    const result = buildLongJumpPreview({ profile: { running_long_jump_feet: 20 }, mode: 'running',
      from: { x: 0, y: 0 }, to: { x: 4, y: 0 }, terrainDetails: buildGridTerrainSets(grid).terrainDetails,
      turnState: { movement_max: 6 } })
    expect(result.totalCost).toBe(6)
    expect(result.notice).toContain('DC10杂技')
    expect(result.blockedReason).toBe('')
  })
})
