import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'
import actualReadyLog from './fixtures/shatter-ready-cw-log.json'
import actualZeroLog from './fixtures/shatter-zero-cw-log.json'

afterEach(cleanup)
const log = dice => JSON.parse(JSON.stringify({ role: 'player', content: '准备的碎裂术已释放。',
  dice_result: { type: 'ready_spell', spell_name: '碎裂术', dice } }))

it('keeps every saved Bard roll and paid resource in the restored Ready log while displaying only the greatest shared reduction', () => {
  render(<CombatLogEntry log={log({ cutting_words_aggregation: 'max', shared_damage_reduction: 6,
    cutting_words_choices: [
      { reactor_id: 'bard-a', reactor_name: '诗人甲', reaction_type: 'cutting_words_damage', die: 'd8', roll: 6,
        spent: true, reaction_spent: true, uses_remaining: 1, damage_roll_before: 15, damage_roll_after: 9, damage_prevented: 6 },
      { reactor_id: 'bard-b', reactor_name: '诗人乙', reaction_type: 'cutting_words_damage', die: 'd6', roll: 2,
        spent: true, reaction_spent: true, uses_remaining: 0, damage_roll_before: 9, damage_roll_after: 9, damage_prevented: 0 },
    ] })} />)
  expect(screen.getByText('切割之语 · 诗人甲：d8 = 6；消耗反应；消耗 1 次吟游激励；当时剩余 1 次')).toBeVisible()
  expect(screen.getByText('切割之语 · 诗人乙：d6 = 2；消耗反应；消耗 1 次吟游激励；当时剩余 0 次')).toBeVisible()
  expect(screen.getByText('共享伤害：各诗人原骰取最大值，不累加；实际减值 6')).toBeVisible()
  expect(screen.getByLabelText('战报骰子')).not.toHaveTextContent(/实际减值 8|伤害 6.*诗人甲|bard-a/)
})

it('preserves capped reduction and a declined choice without inventing missing old dice or resource facts', () => {
  const view = render(<CombatLogEntry log={log({ cutting_words_aggregation: 'max', shared_damage_reduction: 3,
    cutting_words_choices: [
      { reactor_name: '原诗人', reaction_type: 'cutting_words_damage', roll: 6 },
      { reactor_name: '观望诗人', reaction_type: 'decline', roll: 0, spent: false, reaction_spent: false,
        damage_roll_before: 0, damage_roll_after: 0, damage_prevented: 0 },
    ] })} />)
  expect(screen.getByText('切割之语 · 原诗人：原骰 6')).toBeVisible()
  expect(screen.getByText('观望诗人：放弃切割之语；未消耗反应或吟游激励')).toBeVisible()
  expect(screen.getByText('共享伤害：各诗人原骰取最大值，不累加；实际减值 3')).toBeVisible()
  expect(screen.getByLabelText('战报骰子')).not.toHaveTextContent(/d6|d8|消耗 1 次|当时剩余/)
  view.rerender(<CombatLogEntry log={log({ shared_damage_reduction: 3 })} />)
  expect(screen.queryByText(/原诗人|观望诗人/)).not.toBeInTheDocument()
})

it('renders the exact post-fix HTTP session logs for Ready and two-Bard zero damage after refresh', () => {
  const view = render(<CombatLogEntry log={actualReadyLog} />)
  expect(screen.getByText('切割之语 · Outside Bard 0：d8 = 3；消耗反应；消耗 1 次吟游激励；当时剩余 1 次')).toBeVisible()
  expect(screen.getByText('共享伤害：各诗人原骰取最大值，不累加；实际减值 3')).toBeVisible()
  expect(screen.getByText('物体 Wooden crate：雷鸣伤害 6；剩余 HP 12/18')).toBeVisible()
  view.rerender(<CombatLogEntry log={actualZeroLog} />)
  expect(screen.getByText('切割之语 · Outside Bard 0：d8 = 5；消耗反应；消耗 1 次吟游激励；当时剩余 1 次')).toBeVisible()
  expect(screen.getByText('切割之语 · Outside Bard 1：d8 = 2；消耗反应；消耗 1 次吟游激励；当时剩余 1 次')).toBeVisible()
  expect(screen.getByText('共享伤害：各诗人原骰取最大值，不累加；实际减值 3')).toBeVisible()
  expect(screen.getByText('物体 Wooden crate：雷鸣伤害 0；剩余 HP 18/18')).toBeVisible()
})
