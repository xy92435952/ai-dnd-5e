import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'

afterEach(cleanup)
// Frozen public contract examples, not captured HTTP responses. No private area plan.
const ignition = { id: 'crate', name: '木箱', target_kind: 'object', effect: 'ignition',
  hp_before: 18, hp_current: 18, hp_max: 18, burning: true, ignited: true }
const result = { role: 'player', content: '火球术结算。', dice_result: {
  type: 'spell_result', spell_name: '火球术', damage: 36,
  dice: { area_center: { x: 8, y: 5 }, base_roll: { count: 8, faces: 6, rolls: [3,3,3,3,3,3,3,3], total: 24 },
    target_results: [
      { target_id: 'ward', target_name: '同伴', damage: 24,
        save: { ability: 'dex', total: 6, dc: 14, success: false } },
      { target_id: 'enemy', target_name: '守卫', damage: 12,
        save: { ability: 'dex', total: 18, dc: 14, success: true, cover_bonus: 2 } },
    ], object_results: [ignition] },
} }

it('renders the saved actual explosion point with distinct public saves and ignition through existing dice containers', () => {
  const view = render(<CombatLogEntry log={result} />)
  expect(screen.getByText('实际爆点：(8, 5)')).toBeVisible()
  expect(screen.getByText(/同伴：.*6.*DC 14.*失败.*伤害 24/)).toBeVisible()
  expect(screen.getByText(/守卫：.*18.*DC 14.*成功.*掩护 \+2.*伤害 12/)).toBeVisible()
  expect(screen.getByText('物体 木箱：已点燃；HP 18/18（未受物体伤害）')).toBeVisible()
  view.rerender(<CombatLogEntry log={{ ...result, dice_result: {
    ...result.dice_result, type: 'ready_action', action_type: 'spell', dice: undefined,
    dice_detail: result.dice_result.dice,
  } }} />)
  expect(screen.getByText('实际爆点：(8, 5)')).toBeVisible()
  expect(screen.getByText(/同伴：.*失败.*伤害 24/)).toBeVisible()
})

it('renders Fireball pure ignition without an invented aggregate zero damage or dice event', () => {
  render(<CombatLogEntry log={{ role: 'player', content: '火球点燃了木箱。', dice_result: {
    type: 'ready_action', action_type: 'spell', spell_name: '火球术', damage: 0,
    dice: { area_center: { x: 7, y: 5 }, target_results: [], object_results: [ignition] },
  } }} />)
  expect(screen.getByLabelText('战报效果')).toHaveTextContent('实际爆点：(7, 5)')
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.queryByText('伤害 0')).not.toBeInTheDocument()
})

it('does not invent a center for old Fireball logs or hide a real creature zero-damage result', () => {
  const view = render(<CombatLogEntry log={{ ...result, dice_result: {
    ...result.dice_result, damage: 0, dice: { object_results: [ignition],
      target_results: [{ target_id: 'immune', damage: 0, save: { ability: 'dex', total: 20, dc: 14, success: true } }] },
  } }} />)
  expect(screen.queryByText(/实际爆点/)).not.toBeInTheDocument()
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 0')
  view.rerender(<CombatLogEntry log={{ ...result, dice_result: {
    ...result.dice_result, dice: { ...result.dice_result.dice, area_center: { x: null, y: 5 } },
  } }} />)
  expect(screen.queryByText(/实际爆点/)).not.toBeInTheDocument()
})
