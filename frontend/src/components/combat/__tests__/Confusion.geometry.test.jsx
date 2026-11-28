import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import SpellModal from '../SpellModal'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'

const spell = {
  level: 4, name: '混乱术', name_en: 'Confusion', aoe: true, aoe_radius_tiles: 2,
  range: 18, type: 'control', save: 'wis', condition: 'confused', concentration: true,
  desc: '90尺内10尺半径球形范围内的生物分别作感知豁免。专注最多1分钟，每升一环半径增加5尺。',
  support: { combat_mode: 'action' },
}
const combat = {
  entity_positions: {
    caster: { x: 7, y: 1 }, ground: { x: 7, y: 4 }, edge: { x: 9, y: 5 },
    raised: { x: 7, y: 4, z: 10 }, upcast: { x: 9, y: 6 }, hiddenByWall: { x: 5, y: 5 },
  },
  entities: Object.fromEntries(['caster', 'ground', 'edge', 'raised', 'upcast', 'hiddenByWall'].map(id =>
    [id, { name: id, hp_current: 100, is_enemy: id !== 'caster' }])),
  grid_data: { '6_5': 'wall' },
}

describe('Confusion sphere', () => {
  it('uses the selected ring and three-dimensional distance after checking walls', () => {
    const aim = { spell, combat, playerId: 'caster', aoeHover: '7_5' }
    expect(collectSpellCastTargetIds({ ...aim, level: 4 })).toEqual(['ground', 'edge'])
    expect(collectSpellCastTargetIds({ ...aim, level: 5 })).toEqual(['ground', 'edge', 'raised', 'upcast'])
    expect(collectSpellCastTargetIds({ ...aim, aoeHover: '7_5_10', level: 4 })).toEqual(['raised'])
    const cells = buildAoeCells({ aoePreview: buildSpellAoePreview(spell, 5),
      aoeHover: '5_5', origin: { x: 7, y: 5 }, gridData: combat.grid_data })
    expect(cells.center).toBe('7_5')
    expect(cells.ring.has('5_5')).toBe(false)
  })

  it('keeps the fixed five-ring center when changing altitude', () => {
    const onSpellHover = vi.fn()
    render(<SpellModal spells={[spell]} slots={{ '4th': 1, '5th': 1 }} cantrips={[]}
      combat={combat} playerId="caster" selectedTarget="ground" onSpellHover={onSpellHover} />)
    fireEvent.click(screen.getByRole('tab', { name: /5 环法术/ }))
    fireEvent.click(screen.getByRole('option', { name: '选择 混乱术' }))
    fireEvent.click(screen.getByRole('button', { name: /raised 7,4/ }))
    fireEvent.change(screen.getByLabelText('混乱术球心高度（尺）'), { target: { value: '10' } })
    expect(onSpellHover).toHaveBeenLastCalledWith(expect.objectContaining({ name_en: 'Confusion' }), '7_4_10', 5)
    expect(screen.getByText(/球形 · 半径 15 尺/)).toHaveTextContent('高度 10 尺')
    expect(screen.getByText('3 个：ground、edge、raised')).toBeInTheDocument()
    expect(screen.getByText('+1 环 · 半径增加 5 尺')).toBeInTheDocument()
  })

  it('offers a ninth-ring slot and submits the associated 35-foot sphere', () => {
    const onCast = vi.fn()
    render(<SpellModal spells={[spell]} slots={{ '4th': 0, '9th': 1 }} cantrips={[]}
      combat={combat} playerId="caster" onCast={onCast} />)
    expect(screen.queryByRole('tab', { name: /8 环法术/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: /9 环法术/ }))
    fireEvent.click(screen.getByRole('option', { name: '选择 混乱术' }))
    fireEvent.click(screen.getByRole('button', { name: /raised 7,4/ }))
    expect(screen.getByText(/球形 · 半径 35 尺/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '施放【混乱术】' }))
    expect(onCast).toHaveBeenCalledWith(expect.objectContaining({ name_en: 'Confusion' }), 9,
      expect.objectContaining({ aoe_center: '7_4' }))
  })
})
