import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'

afterEach(cleanup)

it('renders only the saved public object injury, distinct from creature save results', () => {
  const objects = [{ id: 'crate', name: '木箱', target_kind: 'object', damage_type: 'thunder',
    damage: 6, hp_before: 18, hp_current: 12, hp_max: 18, burning: false, destroyed: false },
  { id: 'statue', name: '石像', target_kind: 'object', damage_type: 'thunder',
    damage: 0, hp_before: 20, hp_current: 20, hp_max: 20, burning: false, destroyed: false }]
  const dice = { type: 'spell_result', spell_name: '碎裂术', dice: { object_results: objects } }
  const view = render(<CombatLogEntry log={{ role: 'player', content: '碎裂术完成。', dice_result: dice }} />)
  expect(screen.getByText('物体 木箱：雷鸣伤害 6；剩余 HP 12/18')).toBeVisible()
  expect(screen.getByText('物体 石像：雷鸣伤害 0；剩余 HP 20/20')).toBeVisible()
  expect(screen.getByLabelText('战报骰子')).not.toHaveTextContent(/AC|豁免/)
  view.rerender(<CombatLogEntry log={{ role: 'player', content: '碎裂术完成。',
    dice_result: { ...dice, dice: { object_results: [] } } }} />)
  expect(screen.queryByText(/物体 木箱|物体 石像/)).not.toBeInTheDocument()
})
