import { useRef, useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { useCombatPageActions } from '../../../hooks/useCombatPageActions'
import SpellModal from '../SpellModal'

const spell = { name: '碎裂术', name_en: 'Shatter', level: 2, type: 'damage', casting_time: 'action',
  aoe: true, range: 12, save: 'con', damage_dice: '3d8', desc: '10尺半径，体质豁免，雷鸣伤害。' }
const combat = { combat_id: 'shatter-combat', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'caster' }], turn_states: { caster: {} }, grid_data: {},
  entities: { caster: { id: 'caster', name: '法师', hp_current: 30 },
    ward: { id: 'ward', name: '移动同伴', hp_current: 30 },
    other: { id: 'other', name: '另一生物', hp_current: 30 } },
  entity_positions: { caster: { x: 5, y: 5 }, ward: { x: 6, y: 5 }, other: { x: 7, y: 5 } } }
const noop = () => {}
function Dialog({ selectedTarget = 'ward', hover = null, value = spell, onReady, onCast = noop }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const processingRef = useRef(false)
  const actions = useCombatPageActions({ sessionId: 'shatter-session', playerId: 'caster', selectedTarget,
    combat, canActThisTurn: true, isProcessing: busy, processingRef, setIsProcessing: setBusy,
    setError, addLog: noop, onLoadCombat: async () => ({ combat }) })
  return <><p role="alert">{error}</p>{actions.checkNeedsRecovery &&
    <button onClick={actions.handleRecoverCheck}>恢复原准备</button>}
    <SpellModal spells={[value]} slots={{ '2nd': 2, '3rd': 1 }} quickPick={value.name}
      combat={combat} playerId="caster" selectedTarget={selectedTarget} aoeHover={hover}
      onCast={onCast} onReady={onReady || actions.handleReadySpell} onClose={noop} />
  </>
}
beforeEach(() => { post.mockReset(); sessionStorage.clear() })
afterEach(() => { cleanup(); sessionStorage.clear() })

it('requires a fixed Shatter center and keeps the moving trigger distinct from the area', async () => {
  const ready = vi.fn()
  const view = render(<Dialog onReady={ready} />)
  const button = await screen.findByRole('button', { name: '准备【碎裂术】' })
  expect(button).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '空格 5,6 · 5 尺' }))
  view.rerender(<Dialog onReady={ready} hover="7_5" />)
  expect(button).toBeEnabled()
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('固定中心 (5, 6)')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('全体生物')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('法术位')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('专注')
  fireEvent.click(button)
  expect(ready).toHaveBeenCalledWith(spell, 2, 'ward', { aoe_center: '5_6' })
})

it('transports and recovers the same Ready center and trigger through actual page, check and client', async () => {
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({ narration: '准备完成' })
  const first = render(<Dialog />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,6 · 5 尺' }))
  const button = screen.getByRole('button', { name: '准备【碎裂术】' })
  expect(button).toBeEnabled()
  fireEvent.click(button)
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0]).toEqual(['/game/combat/shatter-session/ready-action', expect.objectContaining({
    entity_id: 'caster', target_id: 'ward', action_type: 'spell', spell_name: '碎裂术', spell_level: 2,
    aoe_center: '5_6', request_id: expect.any(String), expected_turn_token: '1:0:caster' })])
  first.unmount()
  render(<Dialog selectedTarget="other" hover="7_5" />)
  fireEvent.click(await screen.findByRole('button', { name: '恢复原准备' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
  await waitFor(() => expect(screen.queryByRole('button', { name: '恢复原准备' })).not.toBeInTheDocument())
})

it('preserves ordinary center submission, warns about allies, and keeps other area Ready unsupported', async () => {
  const cast = vi.fn()
  const view = render(<Dialog onCast={cast} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,6 · 5 尺' }))
  expect(screen.getByText(/也可能影响友军和自己/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '施放【碎裂术】' }))
  expect(cast).toHaveBeenCalledWith(spell, 2, { aoe_center: '5_6' })
  view.unmount()
  const other = { ...spell, name: '火墙术', name_en: 'Wall of Fire', level: 4 }
  render(<Dialog value={other} hover="7_5" />)
  const ready = await screen.findByRole('button', { name: '准备【火墙术】' })
  expect(ready).toBeDisabled()
  expect(ready).toHaveAttribute('title', '当前准备法术使用单个触发目标')
})
