import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'
import SpellModal from '../SpellModal'

afterEach(cleanup)
const spell = { name: '灼热之手', name_en: 'Burning Hands', level: 1, aoe: true, range: 3,
  type: 'damage', save: 'dex', damage_dice: '3d6', desc: '15尺锥形火焰。', casting_time: 'action' }
const origin = { x: 5, y: 5 }
const combat = { combat_id: 'burning-geometry', turn_states: { caster: {} }, grid_data: {},
  entity_positions: { caster: origin, edge: { x: 7, y: 6 }, outside: { x: 7, y: 7 }, trigger: { x: 2, y: 5 } },
  entities: { caster: { id: 'caster', name: '自己法师', hp_current: 30 },
    edge: { id: 'edge', name: '边界同伴', hp_current: 30 },
    outside: { id: 'outside', name: '锥外敌人', is_enemy: true, hp_current: 30 },
    trigger: { id: 'trigger', name: '移动触发者', hp_current: 30 } } }

it('uses the ruled narrow axial cone in all eight directions and leaves other cones unchanged', () => {
  const east = [[1, 0], [2, -1], [2, 0], [2, 1], [3, -1], [3, 0], [3, 1]]
  const diagonal = [[1, 1], [1, 2], [2, 1], [2, 2], [1, 3], [3, 1]]
  for (const [dx, dy] of [[1,0],[-1,0],[0,1],[0,-1],[1,1],[1,-1],[-1,1],[-1,-1]]) {
    const expected = Math.abs(dx) && Math.abs(dy) ? diagonal.map(([x,y]) => [x*dx,y*dy])
      : east.map(([x,y]) => dx ? [x*dx,y] : [y,x*dy])
    const result = buildAoeCells({ aoePreview: buildSpellAoePreview(spell), origin,
      aoeHover: `${5+dx*3}_${5+dy*3}` })
    expect(result.ring).toEqual(new Set(expected.map(([x,y]) => `${5+x}_${5+y}`)))
    expect(result.ring.has('5_5')).toBe(false)
  }
  const other = { ...spell, name: '其他锥形', name_en: 'Other Cone' }
  expect(buildAoeCells({ aoePreview: buildSpellAoePreview(other), origin, aoeHover: '8_5' }).ring.has('7_7')).toBe(true)
})

it('blocks solid paths, respects an explicit origin choice and does not treat darkness or partial cover as solid', () => {
  const preview = buildSpellAoePreview({ ...spell, area_include_origin: true })
  const blocked = buildAoeCells({ aoePreview: preview, origin, aoeHover: '8_5', gridData: { '6_5': 'wall' } })
  expect(blocked.ring.has('5_5')).toBe(true)
  expect(blocked.ring.has('6_5')).toBe(false)
  expect(blocked.ring.has('8_5')).toBe(false)
  for (const value of ['half_cover', 'three_quarters_cover', 'difficult', { terrain: 'darkness', blocks_sight: true }]) {
    expect(buildAoeCells({ aoePreview: preview, origin, aoeHover: '8_5', gridData: { '6_5': value } }).ring.size).toBe(8)
  }
  expect(collectSpellCastTargetIds({ spell: { ...spell, area_include_origin: true }, playerId: 'caster', combat, aoeHover: '8_5' }))
    .toEqual(['caster', 'edge'])
})

it('shows actual cone membership and saves relative Ready direction separately from its moving trigger', async () => {
  const cast = vi.fn(), ready = vi.fn(), hover = vi.fn()
  render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '1st': 2 }} combat={combat}
    playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onClose={() => {}} onSpellHover={hover} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 8,5 · 15 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('边界同伴')
  expect(plan).not.toHaveTextContent(/锥外敌人|移动触发者/)
  const include = screen.getByRole('checkbox', { name: '包含施法者所在格' })
  expect(include).not.toBeChecked()
  fireEvent.click(include)
  expect(plan).toHaveTextContent('自己法师')
  expect(hover.mock.calls.at(-1)[0]).toMatchObject({ area_include_origin: true })
  fireEvent.click(screen.getByRole('button', { name: '准备【灼热之手】' }))
  expect(ready).toHaveBeenCalledWith(spell, 1, 'trigger', { aoe_direction: '1_0', area_include_origin: true })
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('释放时以你当时的位置')
  fireEvent.click(screen.getByRole('button', { name: '施放【灼热之手】' }))
  expect(cast).toHaveBeenCalledWith(spell, 1, { aoe_center: '8_5', area_include_origin: true })
})

it('allows a pure object cone without inferring flammability or object damage, but rejects a zero direction', async () => {
  const scene = { ...combat, entity_positions: { caster: origin, trigger: { x:2,y:5 } },
    entities: { caster: combat.entities.caster, trigger: combat.entities.trigger },
    objects: [{ id:'crate', name:'箱子', hp_current:18, hp_max:18, position:{x:7,y:5} }] }
  const dialog = point => <SpellModal spells={[spell]} quickPick={spell.name} slots={{ '1st':2 }} combat={scene}
    playerId="caster" selectedTarget="trigger" aoeHover={point} onCast={() => {}} onReady={() => {}} onClose={() => {}} />
  const view = render(dialog('8_5'))
  expect(await screen.findByRole('button', {name:'施放【灼热之手】'})).toBeEnabled()
  expect(screen.getByRole('region', {name:'施法计划'})).toHaveTextContent('当前可见生物 0')
  expect(screen.getByText(/可燃物体.*点燃/)).toHaveTextContent('不造成物体伤害')
  view.rerender(dialog('5_5'))
  expect(screen.getByRole('button', {name:'施放【灼热之手】'})).toBeDisabled()
  expect(screen.getByRole('button', {name:'准备【灼热之手】'})).toBeDisabled()
})
