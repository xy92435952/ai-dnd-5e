import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'
import SpellModal from '../SpellModal'
import serverVectors from './fixtures/lightning-bolt-150/geometry-vectors.json'

afterEach(cleanup)
const spell = { name: '闪电箭', name_en: 'Lightning Bolt', level: 3, aoe: true, range: 20,
  type: 'damage', save: 'dex', damage_dice: '8d6', desc: '100尺长、5尺宽直线闪电。', casting_time: 'action' }
const origin = { x: 5, y: 5 }
const combat = { combat_id: 'lightning-geometry', turn_states: { caster: {} }, grid_data: {},
  entity_positions: { caster: origin, ally: { x: 7, y: 5 }, outside: { x: 7, y: 6 }, trigger: { x: 2, y: 5 } },
  entities: { caster: { id: 'caster', name: '自己法师', hp_current: 30 },
    ally: { id: 'ally', name: '线内同伴', hp_current: 30 },
    outside: { id: 'outside', name: '线外敌人', is_enemy: true, hp_current: 30 },
    trigger: { id: 'trigger', name: '移动触发者', hp_current: 30 } } }

it('previews the 100-foot line in all eight directions with no half-cell extension or origin by default', () => {
  for (const [dx, dy] of [[1,0],[-1,0],[0,1],[0,-1],[1,1],[1,-1],[-1,1],[-1,-1]]) {
    const expected = new Set()
    for (let step = 1; step <= (dx && dy ? 14 : 20); step++) {
      const x = 5 + dx * step, y = 5 + dy * step
      if (x >= 0 && x < 20 && y >= 0 && y < 12) expected.add(`${x}_${y}`)
    }
    const result = buildAoeCells({ aoePreview: buildSpellAoePreview(spell), origin,
      aoeHover: `${5+dx*3}_${5+dy*3}` })
    expect(result.ring).toEqual(expected)
    expect(result.center).toBe('5_5')
  }
  expect(buildAoeCells({ aoePreview: buildSpellAoePreview({ ...spell, name: 'Other', name_en: 'Other' }),
    origin, aoeHover: '8_5' }).center).toBe('8_5')
})

it('blocks a direct solid wall and closed diagonal gap but not a single side wall, darkness or partial cover', () => {
  const cells = (gridData, point = '8_8', include = false) => buildAoeCells({ origin, gridData,
    aoeHover: point, aoePreview: buildSpellAoePreview({ ...spell, area_include_origin: include }) }).ring
  expect(cells({ '6_5': 'wall', '5_6': 'total_cover' }).size).toBe(0)
  expect(cells({ '6_5': 'wall' }).has('8_8')).toBe(true)
  expect(cells({ '6_6': 'wall' }).has('8_8')).toBe(false)
  expect(cells({ '6_5': 'wall' }, '8_5', true)).toEqual(new Set(['5_5']))
  for (const terrain of ['half_cover', 'three_quarters_cover', 'difficult', { terrain: 'darkness', blocks_sight: true }]) {
    expect(cells({ '6_5': terrain }, '8_5').has('19_5')).toBe(true)
  }
  expect(collectSpellCastTargetIds({ spell: { ...spell, area_include_origin: true }, playerId: 'caster', combat,
    aoeHover: '8_5' })).toEqual(['caster', 'ally'])
})

it('matches all saved backend direction, wall and origin vectors on the current 20 by 12 board', () => {
  for (const row of serverVectors) {
    const cells = buildAoeCells({ origin: row.origin, gridData: row.grid, aoeHover: row.point,
      aoePreview: buildSpellAoePreview({ ...spell, area_include_origin: row.include }) })
    expect([...cells.ring].sort()).toEqual(row.cells)
  }
})

it('selects a direction in the actual modal and keeps the moving Ready trigger separate from the line and origin option', async () => {
  const cast = vi.fn(), ready = vi.fn()
  render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '3rd': 2 }} combat={combat}
    playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onClose={() => {}} />)
  expect(await screen.findByRole('button', { name: '施放【闪电箭】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '准备【闪电箭】' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '空格 8,5 · 15 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('线内同伴')
  expect(plan).not.toHaveTextContent(/线外敌人|移动触发者/)
  expect(plan).toHaveTextContent('100 尺长、5 尺宽')
  expect(plan).toHaveTextContent('方向点 8, 5')
  fireEvent.click(screen.getByRole('checkbox', { name: '包含施法者所在格' }))
  expect(plan).toHaveTextContent('自己法师')
  fireEvent.click(screen.getByRole('button', { name: '准备【闪电箭】' }))
  expect(ready).toHaveBeenCalledWith(spell, 3, 'trigger', { aoe_direction: '1_0', area_include_origin: true })
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('释放时以你当时的位置')
  fireEvent.click(screen.getByRole('button', { name: '施放【闪电箭】' }))
  expect(cast).toHaveBeenCalledWith(spell, 3, { aoe_center: '8_5', area_include_origin: true })
})

it('keeps pure object eligibility on the server and allows a wall direction without claiming that the line crosses it', async () => {
  const scene = { ...combat, grid_data: { '6_5': 'wall' },
    entities: { caster: combat.entities.caster, trigger: combat.entities.trigger },
    entity_positions: { caster: origin, trigger: { x: 2, y: 5 } },
    objects: [{ id: 'crate', name: '箱子', hp_current: 18, hp_max: 18, position: { x: 7, y: 5 } }] }
  render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '3rd': 2 }} combat={scene}
    playerId="caster" selectedTarget="trigger" onCast={() => {}} onReady={() => {}} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '阻挡 6,5 · 5 尺' }))
  expect(screen.getByRole('button', { name: '施放【闪电箭】' })).toBeEnabled()
  expect(screen.getByRole('button', { name: '准备【闪电箭】' })).toBeEnabled()
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('当前可见生物 0')
  expect(plan).toHaveTextContent('场景物体由施法结算确认')
  expect(plan).not.toHaveTextContent(/没有可结算目标|300 尺|箱子/)
  expect(screen.getByText(/可燃物体.*点燃/)).toHaveTextContent('不造成物体伤害')
})
