import { beforeEach, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import InventoryPanel from '../InventoryPanel'
import { charactersApi } from '../../../api/client'

vi.mock('../../../api/client', () => ({ charactersApi: {
  mageArmorOptions: vi.fn().mockResolvedValue({ can_cast: false, effects: [] }),
  secondWind: vi.fn(), pendingCommand: vi.fn(), recoverCommand: vi.fn(),
} }))

const hero = { id: 'fighter', session_id: 'campaign', char_class: 'Fighter', level: 9,
  hp_current: 5, hp_max: 60, class_resources: {}, equipment: {}, conditions: [],
  command_context: { expected_session_revision: 1, combat_active: false } }
beforeEach(() => vi.clearAllMocks())

it('submits once during double clicks and applies the refreshed character snapshot', async () => {
  let complete
  charactersApi.secondWind.mockImplementation(() => new Promise(resolve => { complete = resolve }))
  const changed = vi.fn()
  render(<InventoryPanel character={hero} onCharacterChange={changed} />)
  const button = screen.getByRole('button', { name: '使用活力恢复' })
  fireEvent.click(button)
  fireEvent.click(button)
  expect(charactersApi.secondWind).toHaveBeenCalledTimes(1)
  expect(charactersApi.secondWind).toHaveBeenCalledWith('fighter')
  const current = { ...hero, hp_current: 18, class_resources: { second_wind_used: true } }
  await act(async () => complete({ narration: '恢复了13点生命。', character_snapshot: current }))
  expect(changed).toHaveBeenCalledWith(current)
  expect(screen.getByText('恢复了13点生命。')).toBeInTheDocument()
})

it.each([
  [{ class_resources: { second_wind_used: true } }, '本次已用完'],
  [{ hp_current: 60 }, '生命值已满'],
  [{ hp_current: 0 }, '当前无法行动'],
  [{ conditions: ['stunned'] }, '当前无法行动'],
  [{ command_context: { combat_active: true } }, '战斗技能栏'],
  [{ session_id: null }, '进入战役'],
])('explains why the ability is unavailable for %j', async (changes, reason) => {
  render(<InventoryPanel character={{ ...hero, ...changes }} />)
  expect(screen.getByRole('button', { name: '使用活力恢复' })).toBeDisabled()
  expect(screen.getByText(new RegExp(reason))).toBeInTheDocument()
  await act(async () => {})
})

it('recovers an uncertain result from the existing saved-command control', async () => {
  const changed = vi.fn()
  charactersApi.pendingCommand.mockReturnValue('original second wind request')
  const current = { ...hero, hp_current: 2 }
  charactersApi.recoverCommand.mockResolvedValue({ hp_after: 18, character_snapshot: current })
  render(<InventoryPanel character={hero} onCharacterChange={changed} />)
  expect(screen.getByRole('button', { name: '使用活力恢复' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '确认角色操作结果' }))
  await waitFor(() => expect(changed).toHaveBeenCalledWith(current))
  expect(charactersApi.secondWind).not.toHaveBeenCalled()
})
