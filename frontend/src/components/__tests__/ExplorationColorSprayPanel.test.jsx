import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import ExplorationAreaSpellPanel from '../ExplorationSleepPanel'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  explorationColorSprayView: vi.fn(), castExplorationColorSpray: vi.fn(),
  recoverExplorationColorSpray: vi.fn(), pendingExplorationColorSpray: vi.fn(),
} }))
const props = { sessionId: 'save', characterId: 'hero', userId: 'user', revision: 0, spell: 'color-spray' }
const origin = { x: 24, y: 3, z: 0 }
const initial = { session_revision: 7, world_tick: 3, board: { width: 32, height: 8, origin }, slot_levels: [1, 2] }
const preview = { ...initial, preview: { actual_center: origin, targets: [{ name: '巡逻卫兵' }] } }

beforeEach(() => {
  vi.resetAllMocks()
  gameApi.explorationColorSprayView.mockResolvedValue(initial)
})

it('locks the direction and origin choice to the verified preview before sending the selected ring', async () => {
  const onChanged = vi.fn()
  gameApi.explorationColorSprayView.mockResolvedValueOnce(initial).mockResolvedValue(preview)
  gameApi.castExplorationColorSpray.mockResolvedValue({ narration: '生命池 16。', affected_names: ['巡逻卫兵'] })
  render(<ExplorationAreaSpellPanel {...props} onChanged={onChanged} />)
  fireEvent.click(await screen.findByText('探索施法 · 七彩喷射'))
  const inspect = screen.getByRole('button', { name: '预览七彩喷射范围' })
  expect(inspect).toBeDisabled()
  fireEvent.change(screen.getByRole('combobox', { name: '锥形方向' }), { target: { value: '1_0' } })
  fireEvent.click(inspect)
  expect(await screen.findByText(/锥形原点.*向东延伸 15 尺/)).toBeVisible()
  expect(gameApi.explorationColorSprayView).toHaveBeenLastCalledWith('save', 'hero', { direction: '1_0', include_origin: false })
  expect(gameApi.castExplorationColorSpray).not.toHaveBeenCalled()
  fireEvent.click(screen.getByLabelText('包含施法者所在格'))
  expect(screen.queryByRole('button', { name: '施放七彩喷射' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '施法资源' }), { target: { value: '2' } })
  expect(screen.getByText(/8d10 生命池/)).toBeVisible()
  fireEvent.click(inspect)
  const cast = await screen.findByRole('button', { name: '施放七彩喷射' })
  fireEvent.click(cast)
  expect(gameApi.castExplorationColorSpray).toHaveBeenCalledWith('save', 'hero', 'user', {
    expected_session_revision: 7, expected_world_tick: 3, direction: '1_0', include_origin: true,
    spell_level: 2, resource: 'slot', metamagic: null,
  })
  expect(await screen.findByText(/失明：巡逻卫兵/)).toBeVisible()
  expect(onChanged).toHaveBeenCalledOnce()
})

it('requires an explicit recovery action after reload', async () => {
  gameApi.pendingExplorationColorSpray.mockReturnValue(true)
  gameApi.recoverExplorationColorSpray.mockResolvedValue({ narration: '七彩喷射被反制。' })
  render(<ExplorationAreaSpellPanel {...props} />)
  const recovery = await screen.findByRole('button', { name: '取回施法结果' })
  expect(gameApi.recoverExplorationColorSpray).not.toHaveBeenCalled()
  fireEvent.click(recovery)
  await waitFor(() => expect(gameApi.recoverExplorationColorSpray).toHaveBeenCalledWith('save', 'hero', 'user'))
  expect(await screen.findByText('七彩喷射被反制。')).toBeVisible()
  expect(gameApi.castExplorationColorSpray).not.toHaveBeenCalled()
})
