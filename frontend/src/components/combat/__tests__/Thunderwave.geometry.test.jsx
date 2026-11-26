import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { buildAoeCells, buildSpellAoePreview } from '../../../utils/combat'
import SpellModal from '../SpellModal'

afterEach(cleanup)
const spell = { name: '雷鸣波', name_en: 'Thunderwave', level: 1, aoe: true, range: 3,
  type: 'damage', save: 'con', damage_dice: '2d8', desc: '15尺立方区域，推离10尺。', casting_time: 'action' }
const origin = { x: 5, y: 5 }
const combat = { combat_id: 'thunderwave-geometry', turn_states: { caster: {} }, grid_data: {},
  entity_positions: { caster: origin, edge: { x: 8, y: 6 }, outside: { x: 4, y: 5 }, trigger: { x: 2, y: 5 } },
  entities: { caster: { id: 'caster', name: '自己法师', hp_current: 30 },
    edge: { id: 'edge', name: '前缘同伴', hp_current: 30 },
    outside: { id: 'outside', name: '后方敌人', is_enemy: true, hp_current: 30 },
    trigger: { id: 'trigger', name: '移动触发者', hp_current: 30 } } }

it('anchors the cube source face to the caster with inclusive boundaries and signed continuous side offset', () => {
  const cells = (point, offset = 0, include = false) => buildAoeCells({
    aoePreview: buildSpellAoePreview({ ...spell, area_face_offset_ft: offset, area_include_origin: include }),
    origin, aoeHover: point }).ring
  const east = new Set(Array.from({ length: 12 }, (_, i) => `${5 + Math.floor(i / 3)}_${4 + i % 3}`))
  east.delete('5_5')
  expect(cells('8_5')).toEqual(east)
  expect(cells('8_5', 2.5).has('8_7')).toBe(true)
  expect(cells('8_5', -2.5).has('8_7')).toBe(false)
  expect(cells('8_5', 7.5, true)).toHaveLength(16)
  expect(cells('5_8', 7.5).has('2_8')).toBe(true) // Right of south is west.
  const diagonal = cells('8_8')
  expect(diagonal.has('4_6')).toBe(true) // Entry-face boundary behind one axis.
  expect(diagonal.has('8_6')).toBe(true)
  expect(diagonal.has('8_8')).toBe(false)
  const old = buildAoeCells({ aoePreview: { template: 'cube', radius: 3, size: 3 }, origin, aoeHover: '8_5' })
  expect(old.ring.size).toBe(9)
  expect(old.ring.has('9_5')).toBe(true)
})

it('blocks all solid wall paths while keeping source-face cells and optional self distinct', () => {
  const preview = buildSpellAoePreview({ ...spell, area_include_origin: true })
  const result = buildAoeCells({ aoePreview: preview, origin, aoeHover: '8_5', gridData: { '6_5': 'wall' } })
  expect(result.ring.has('5_4')).toBe(true)
  expect(result.ring.has('5_5')).toBe(true)
  expect(result.ring.has('8_5')).toBe(false)
  for (const terrain of ['half_cover', 'three_quarters_cover', 'difficult', 'darkness']) {
    expect(buildAoeCells({ aoePreview: preview, origin, aoeHover: '8_5', gridData: { '6_5': terrain } }).ring.size).toBe(12)
  }
})

it('submits the selected cube offset and Ready heading independently from the moving trigger', async () => {
  const cast = vi.fn(), ready = vi.fn()
  render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '1st': 2 }} combat={combat}
    playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 8,5 · 15 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('前缘同伴')
  expect(plan).toHaveTextContent('方向点 8, 5')
  expect(plan).not.toHaveTextContent('中心 8, 5')
  expect(plan).not.toHaveTextContent('后方敌人')
  fireEvent.change(screen.getByRole('spinbutton', { name: '范围侧向偏移（尺）' }), { target: { value: '1.25' } })
  fireEvent.click(screen.getByRole('checkbox', { name: '包含施法者所在格' }))
  fireEvent.click(screen.getByRole('button', { name: '准备【雷鸣波】' }))
  expect(ready).toHaveBeenCalledWith(spell, 1, 'trigger', {
    aoe_direction: '1_0', area_include_origin: true, area_face_offset_ft: 1.25 })
  fireEvent.click(screen.getByRole('button', { name: '施放【雷鸣波】' }))
  expect(cast).toHaveBeenCalledWith(spell, 1, {
    aoe_center: '8_5', area_include_origin: true, area_face_offset_ft: 1.25 })
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('释放时以你当时的位置')
})

it('allows an empty cube for its audible boom but refuses invalid offsets and zero direction', async () => {
  const scene = { ...combat, entities: { caster: combat.entities.caster, trigger: combat.entities.trigger },
    entity_positions: { caster: origin, trigger: { x: 2, y: 5 } } }
  const dialog = point => <SpellModal spells={[spell]} quickPick={spell.name} slots={{ '1st': 2 }} combat={scene}
    playerId="caster" selectedTarget="trigger" aoeHover={point} onCast={() => {}} onReady={() => {}} onClose={() => {}} />
  const view = render(dialog('8_5'))
  expect(await screen.findByRole('button', { name: '施放【雷鸣波】' })).toBeEnabled()
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('300 尺')
  fireEvent.change(screen.getByRole('spinbutton', { name: '范围侧向偏移（尺）' }), { target: { value: '8' } })
  expect(screen.getByRole('button', { name: '施放【雷鸣波】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '准备【雷鸣波】' })).toBeDisabled()
  view.rerender(dialog('5_5'))
  expect(screen.getByRole('button', { name: '施放【雷鸣波】' })).toBeDisabled()
})

it('aims from the caster’s authored elevation and lists only creatures on that level', async () => {
  const cast = vi.fn(), ready = vi.fn()
  const elevated = { ...combat,
    entity_positions: { ...combat.entity_positions, caster: { ...origin, z: 20 },
      edge: { x: 8, y: 6, z: 20 }, ground: { x: 7, y: 6, z: 0 } },
    entities: { ...combat.entities, ground: { name: '下层守卫', hp_current: 100, is_enemy: true } },
  }
  render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '1st': 2 }} combat={elevated}
    playerId="caster" selectedTarget="trigger" aoeHover="8_5" onCast={cast} onReady={ready} onClose={() => {}} />)
  const action = await screen.findByRole('button', { name: '施放【雷鸣波】' })
  expect(action).toBeEnabled()
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('前缘同伴')
  expect(plan).not.toHaveTextContent('下层守卫')
  fireEvent.click(action)
  expect(cast).toHaveBeenCalledWith(spell, 1, {
    aoe_center: '8_5', area_include_origin: false, area_face_offset_ft: 0,
  })
  fireEvent.click(screen.getByRole('button', { name: '准备【雷鸣波】' }))
  expect(ready).toHaveBeenCalledWith(spell, 1, 'trigger', {
    aoe_direction: '1_0', area_include_origin: false, area_face_offset_ft: 0,
  })
})
