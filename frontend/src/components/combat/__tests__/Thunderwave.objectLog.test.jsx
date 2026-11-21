import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'

afterEach(cleanup)
it('shows saved object displacement and the audible boom without inventing object damage or dice', () => {
  const sound = { effect: 'thunderous_boom', range_ft: 300, origin: { x: 1, y: 3 } }
  const result = { type: 'ready_action', action_type: 'spell', spell_name: '雷鸣波', damage: 0,
    dice: { target_results: [], sound_effect: sound, object_results: [
      { id: 'crate', name: '木箱', effect: 'forced_movement', status: 'moved',
        from: { x: 3, y: 3 }, to: { x: 5, y: 3 }, distance_ft: 10 },
      { id: 'stone', name: '石块', effect: 'forced_movement', status: 'blocked',
        from: { x: 4, y: 4 }, to: { x: 4, y: 4 }, distance_ft: 0, blocked_by: 'obstacle' },
    ] } }
  const log = dice_result => ({ role: 'player', content: '雷鸣波已结算。', dice_result })
  const view = render(<CombatLogEntry log={log(result)} />)
  expect(screen.getByText('物体 木箱：推移 10 尺；(3, 3) → (5, 3)')).toBeVisible()
  expect(screen.getByText('物体 石块：未移动（路径受阻）')).toBeVisible()
  expect(screen.getByText('雷鸣巨响：可在 300 尺内听见')).toBeVisible()
  expect(screen.getByLabelText('战报效果')).not.toHaveTextContent(/伤害|豁免|骰|HP/)
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  view.rerender(<CombatLogEntry log={log({ ...result, dice: { sound_effect: sound, target_results: [], object_results: [] } })} />)
  expect(screen.getByLabelText('战报效果')).toHaveTextContent('雷鸣巨响')
  expect(screen.queryByText('伤害 0')).not.toBeInTheDocument()
  view.rerender(<CombatLogEntry log={log({ ...result, target_results: [{ target_id: 'creature', damage: 0, save: { success: true } }] })} />)
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 0')
})

it('renders saved creature push distance and interruption separately from its damage and save', () => {
  const log = { role: 'player', content: '雷鸣波已结算。', dice_result: {
    spell_name: '雷鸣波', damage: 12, dice: { target_results: [
      { target_id: 'ward', target_name: '同伴', damage: 8,
        save: { ability: 'con', total: 5, dc: 13, success: false },
        forced_movement: { effect: 'forced_movement', from: { x: 4, y: 3 }, to: { x: 5, y: 3 },
          distance_ft: 5, requested_distance_ft: 10, blocked_by: 'occupied', pending_movement: false } },
      { target_id: 'caster', target_name: '法师', damage: 4,
        save: { ability: 'con', total: 4, dc: 13, success: false },
        forced_movement: { effect: 'forced_movement', from: { x: 3, y: 3 }, to: { x: 3, y: 3 },
          distance_ft: 0, requested_distance_ft: 10, blocked_by: 'no_direction', pending_movement: false } },
    ] },
  } }
  render(<CombatLogEntry log={log} />)
  expect(screen.getByText('同伴：推移 5 尺；(4, 3) → (5, 3)；前方被占据')).toBeVisible()
  expect(screen.getByText('法师：未推移；没有推离方向')).toBeVisible()
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 12')
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('同伴：体质豁免 5 / DC 13，失败；伤害 8')
})
