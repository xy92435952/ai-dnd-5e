import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'
import response from './fixtures/lightning-bolt-150/a-lightning-final-response.json'
import session from './fixtures/lightning-bolt-150/a-lightning-final-session.json'
import ignition from './fixtures/lightning-bolt-150/c-pure-ignition-response.json'
import ignitionSession from './fixtures/lightning-bolt-150/c-pure-ignition-session-get.json'

afterEach(cleanup)
it('renders the actual final response and persisted log with original line and individual saves, CW cost and actual damage', () => {
  const live = { role: response.log_role || 'player', content: response.narration,
    dice_result: response.dice_result || response.log_dice_result, log_type: 'combat' }
  const saved = session.logs.find(log => log.dice_result?.dice?.area_origin)
  expect(saved).toBeTruthy()
  const view = render(<CombatLogEntry log={live} />)
  for (const log of [live, saved]) {
    view.rerender(<CombatLogEntry log={log} />)
    const section = screen.getByLabelText('战报骰子')
    expect(section).toHaveTextContent('直线原点 (2, 5) · 方向 (1, 0)')
    expect(section).toHaveTextContent('8d6')
    expect(section).toHaveTextContent('Burning Ward')
    expect(section).toHaveTextContent('Target')
    expect(section).toHaveTextContent('Outside Words')
    expect(section).toHaveTextContent('消耗反应')
    expect(section).toHaveTextContent('实际减值 4')
    expect(section).toHaveTextContent('伤害 10')
    expect(section).not.toHaveTextContent('雷鸣巨响')
  }
})

it('renders the complete actual pure ignition response and GET without fabricated dice, damage or hidden objects', () => {
  const live = { role: ignition.log_role || 'player', content: ignition.narration,
    dice_result: ignition.dice_result || ignition.log_dice_result }
  const saved = ignitionSession.logs.find(log => log.dice_result?.dice?.area_origin)
  expect(saved).toBeTruthy()
  const view = render(<CombatLogEntry log={live} />)
  for (const log of [live, saved]) {
    view.rerender(<CombatLogEntry log={log} />)
    const section = screen.getByLabelText('战报效果')
    expect(section).toHaveTextContent('已点燃')
    expect(section).toHaveTextContent('HP 30/30（未受物体伤害）')
    expect(section).toHaveTextContent('直线原点 (3, 5) · 方向 (1, 0)')
    expect(section).not.toHaveTextContent(/伤害 0|8d6|切割之语|豁免|secret|hidden|carried|stone/i)
    expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  }
})

it('retains genuine creature zero-damage and save facts instead of treating every lightning result as pure ignition', () => {
  const dice = { ...ignition.dice_result, target_results: [
    { target_id: 'saved', target_name: '成功目标', damage: 0, save: { ability: 'dex', success: true, total: 20, dc: 15 } },
  ] }
  render(<CombatLogEntry log={{ dice_result: dice }} />)
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('成功目标')
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 0')
  expect(screen.queryByLabelText('战报效果')).not.toBeInTheDocument()
})
