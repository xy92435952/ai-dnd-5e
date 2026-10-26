import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
const { previewReactionMove } = vi.hoisted(() => ({ previewReactionMove: vi.fn() }))
vi.mock('../../../api/client', () => ({ gameApi: { previewReactionMove } }))
import ReactionPrompt from '../ReactionPrompt'

const prompt = { trigger: 'maneuver_movement', session_id: 'session', combat_id: 'combat',
  pending_reaction_id: 'move-1', reactor_character_id: 'ally', target_id: 'enemy',
  context: '原攻击伤害已经结算', from: { x: 5, y: 5 }, budget_ft: 15 }
const combat = { combat_revision: 1, entity_positions: { ally: { x: 5, y: 5 }, enemy: { x: 6, y: 5 } } }
function props(extra = {}) { return { prompt, combat, currentCharacterId: 'ally', onReact: vi.fn(), onCancel: vi.fn(), ...extra } }
beforeEach(() => { vi.resetAllMocks(); previewReactionMove.mockResolvedValue({ budget_ft: 15, cost_ft: 10, stand_up: false }) })

it('closes an absent beneficiary move and keeps an uncertain request retryable', () => {
  const p = props({ prompt: { ...prompt, cancellation_reason: 'participant_absent', options: [] },
    combat: { ...combat, entity_positions: {} } })
  const view = render(<ReactionPrompt {...p} />)
  expect(screen.queryByRole('button', { name: '检查路线' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '消耗反应并移动' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束已取消的移动' }))
  expect(p.onCancel).toHaveBeenCalledWith(p.prompt)
  expect(previewReactionMove).not.toHaveBeenCalled()
  view.rerender(<ReactionPrompt {...p} retryPending />)
  expect(screen.getByRole('button', { name: '结束已取消的移动' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次移动' }))
  expect(p.onReact).toHaveBeenCalledWith()
})

it('checks and submits the selected evasive option without spending during preview', async () => {
  const p = props({ prompt: { ...prompt, evasive_footwork_available: true } })
  render(<ReactionPrompt {...p} />)
  fireEvent.click(screen.getByRole('button', { name: '向左走一格' }))
  fireEvent.click(screen.getByRole('button', { name: '检查路线' }))
  const confirm = screen.getByRole('button', { name: '消耗反应并移动' })
  await waitFor(() => expect(confirm).toBeEnabled())
  fireEvent.click(screen.getByRole('checkbox', { name: /本次移动使用闪避步法/ }))
  expect(confirm).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '检查路线' }))
  await waitFor(() => expect(confirm).toBeEnabled())
  expect(previewReactionMove).toHaveBeenLastCalledWith('session', expect.objectContaining({ evasive_footwork: true }))
  expect(p.onReact).not.toHaveBeenCalled()
  fireEvent.click(confirm)
  expect(p.onReact).toHaveBeenCalledWith('maneuver_move', 'enemy', 'ally', expect.objectContaining({ evasive_footwork: true }))
})

it('requires a server route check and sends the exact checked path', async () => {
  const p = props()
  render(<ReactionPrompt {...p} />)
  const confirm = screen.getByRole('button', { name: '消耗反应并移动' })
  expect(confirm).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '向左走一格' }))
  fireEvent.click(screen.getByRole('button', { name: '向左下走一格' }))
  fireEvent.click(screen.getByRole('button', { name: '检查路线' }))
  await waitFor(() => expect(confirm).toBeEnabled())
  const path = [{ x: 4, y: 5 }, { x: 3, y: 6 }]
  expect(previewReactionMove).toHaveBeenCalledWith('session', expect.objectContaining({ maneuver_move_path: path,
    character_id: 'ally', target_id: 'enemy', pending_reaction_id: 'move-1', combat_id: 'combat' }))
  fireEvent.click(confirm)
  expect(p.onReact).toHaveBeenCalledWith('maneuver_move', 'enemy', 'ally', expect.objectContaining({ maneuver_move_path: path, maneuver_stand_up: false }))
})

it('invalidates a preview after route edits or a combat revision and keeps decline available', async () => {
  const p = props()
  const view = render(<ReactionPrompt {...p} />)
  fireEvent.click(screen.getByRole('button', { name: '向左走一格' }))
  fireEvent.click(screen.getByRole('button', { name: '检查路线' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '消耗反应并移动' })).toBeEnabled())
  view.rerender(<ReactionPrompt {...p} combat={{ ...combat, combat_revision: 2 }} />)
  expect(screen.getByRole('button', { name: '消耗反应并移动' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '撤销一步' }))
  expect(screen.getByRole('button', { name: '检查路线' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '放弃移动，保留反应' }))
  expect(p.onCancel).toHaveBeenCalledWith(prompt)
})

it('rejects an old preview response after state changes', async () => {
  let finish
  previewReactionMove.mockReturnValue(new Promise(resolve => { finish = resolve }))
  const p = props()
  const view = render(<ReactionPrompt {...p} />)
  fireEvent.click(screen.getByRole('button', { name: '向左走一格' }))
  fireEvent.click(screen.getByRole('button', { name: '检查路线' }))
  view.rerender(<ReactionPrompt {...p} combat={{ ...combat, combat_revision: 2 }} />)
  await act(async () => finish({ budget_ft: 15, cost_ft: 5 }))
  expect(screen.getByRole('button', { name: '消耗反应并移动' })).toBeDisabled()
})

it('shows invalid-route errors without spending a reaction', async () => {
  previewReactionMove.mockRejectedValue(new Error('路线无法通行'))
  const p = props()
  render(<ReactionPrompt {...p} />)
  fireEvent.click(screen.getByRole('button', { name: '向左走一格' }))
  fireEvent.click(screen.getByRole('button', { name: '检查路线' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('路线无法通行'))
  expect(p.onReact).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: '消耗反应并移动' })).toBeDisabled()
})

it('recovers the original move without allowing a second route or decline', () => {
  const p = props({ retryPending: true })
  render(<ReactionPrompt {...p} />)
  expect(screen.queryByRole('button', { name: '向左走一格' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '放弃移动，保留反应' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试上次移动' }))
  expect(p.onReact).toHaveBeenCalledWith()
})

it('never shows route controls to another player', () => {
  render(<ReactionPrompt {...props({ currentCharacterId: 'other' })} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.getByRole('status')).toHaveTextContent('ally')
})
