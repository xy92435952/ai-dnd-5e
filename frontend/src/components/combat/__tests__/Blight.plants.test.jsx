import { useRef, useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import { useCombatPageActions } from '../../../hooks/useCombatPageActions'
import { applyEntityStateUpdate } from '../../../utils/combat'
import SpellModal from '../SpellModal'
import CombatLogEntry from '../CombatLogEntry'

const blight = { name: '枯萎术', name_en: 'Blight', level: 4, type: 'damage', range: 6,
  save: 'con', damage_dice: '8d8', damage_type: 'necrotic' }
const other = { name: '霜能射线', name_en: 'Ray of Frost', level: 0, type: 'damage', range: 12 }
const combat = { combat_id: 'blight-combat', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'caster' }], turn_states: { caster: {} },
  entities: { caster: { id: 'caster', hp_current: 100 }, ward: { id: 'ward', name: '移动同伴', hp_current: 100 } },
  entity_positions: { caster: { x: 1, y: 1 }, ward: { x: 5, y: 1 } },
  objects: [{ id: 'crate', name: '木箱', hp_current: 18, hp_max: 18, position: { x: 3, y: 1 } }],
  plants: [{ id: 'fern', name: '蕨草', target_kind: 'plant', withered: false, position: { x: 4, y: 1 } },
    { id: 'dead', name: '枯死花', withered: true, position: { x: 3, y: 1 } },
    { id: 'far', name: '远处藤蔓', withered: false, position: { x: 8, y: 1 } }] }
const noop = () => {}
function RealDialog({ spell = blight, state = combat }) {
  const [open, setOpen] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const processingRef = useRef(false)
  const deps = { sessionId: 'blight-session', playerId: 'caster', selectedTarget: 'ward', combat: state,
    canActThisTurn: true, isProcessing: busy, processingRef, setIsProcessing: setBusy,
    setError, setCombat: noop, setTurnState: noop, setPlayerSpellSlots: noop, setClassResources: noop,
    setSpellModalOpen: setOpen, setSelectedTarget: noop, setCombatOver: noop, addLog: noop,
    showDice: noop, onLoadCombat: async () => {}, loadCombatSnapshot: async () => {} }
  const flow = useCombatSpellFlow(deps)
  const actions = useCombatPageActions(deps)
  return <><p role="alert">{error}</p>{actions.checkNeedsRecovery && <button onClick={actions.handleRecoverCheck}>恢复准备</button>}
    {open && <SpellModal spells={[spell]} slots={{ '4th': 2, '5th': 1 }} cantrips={spell.level === 0 ? [spell.name] : []}
      quickPick={spell.name} combat={state} playerId="caster" selectedTarget="ward"
      onCast={flow.handleCastSpell} onReady={actions.handleReadySpell} onClose={() => setOpen(false)} />}</>
}
beforeEach(() => { post.mockReset(); sessionStorage.clear() })
afterEach(() => { cleanup(); sessionStorage.clear() })

it('sends a selected visible plant through the real modal flow/client and preserves the lost request target', async () => {
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({ pending_spell_id: 'original-blight' })
    .mockResolvedValueOnce({ action: 'reaction_prompt' })
  const first = render(<RealDialog />)
  fireEvent.change(await screen.findByLabelText('枯萎术受术目标'), { target: { value: 'fern' } })
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('蕨草（植物）')
  expect(screen.getByRole('list', { name: '目标适配 枯萎术' })).not.toHaveTextContent(/移动同伴|AC|DC/)
  fireEvent.click(screen.getByRole('button', { name: '施放【枯萎术】' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0]).toEqual(['/game/combat/blight-session/spell-roll', expect.objectContaining({
    caster_id: 'caster', target_id: 'fern', target_ids: ['fern'], spell_level: 4, request_id: expect.any(String) })])
  first.unmount()
  render(<RealDialog />)
  fireEvent.click(await screen.findByRole('button', { name: '施放【枯萎术】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
})

it('keeps a Ready plant separate from the moving trigger and retains the actual paid slot and request on recovery', async () => {
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({ narration: '准备完成' })
  const first = render(<RealDialog />)
  fireEvent.change(await screen.findByLabelText('枯萎术受术目标'), { target: { value: 'far' } })
  expect(screen.getByRole('button', { name: '施放【枯萎术】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '准备【枯萎术】' })).toBeEnabled()
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('远处藤蔓')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('移动同伴')
  fireEvent.click(screen.getByRole('button', { name: '准备【枯萎术】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0]).toEqual(['/game/combat/blight-session/ready-action', expect.objectContaining({
    entity_id: 'caster', target_id: 'ward', spell_target_id: 'far', action_type: 'spell', spell_level: 4 })])
  first.unmount()
  render(<RealDialog />)
  fireEvent.click(await screen.findByRole('button', { name: '恢复准备' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
})

it('does not infer plants from wood, rejects stale/withered plants and scopes the picker to Blight', async () => {
  const view = render(<RealDialog />)
  const picker = await screen.findByLabelText('枯萎术受术目标')
  expect(picker).not.toHaveTextContent('木箱')
  expect(picker).not.toHaveTextContent('HP ?')
  fireEvent.change(picker, { target: { value: 'dead' } })
  expect(screen.getByRole('button', { name: '施放【枯萎术】' })).toBeDisabled()
  fireEvent.change(picker, { target: { value: 'fern' } })
  view.rerender(<RealDialog state={{ ...combat, plants: [] }} />)
  expect(screen.getByRole('button', { name: '准备【枯萎术】' })).toBeDisabled()
  view.unmount()
  render(<RealDialog spell={other} />)
  await screen.findByRole('button', { name: '施放【霜能射线】' })
  expect(screen.queryByLabelText('枯萎术受术目标')).not.toBeInTheDocument()
})

it('renders automatic withering without imaginary damage, HP or save dice but retains a genuine magical zero result', () => {
  const wither = { id: 'fern', name: '蕨草', target_kind: 'plant', effect: 'wither', withered: true }
  const view = render(<CombatLogEntry log={{ dice_result: { spell_name: '枯萎术', damage: 0,
    dice: { object_results: [wither] } } }} />)
  expect(screen.getByLabelText('战报效果')).toHaveTextContent('植物 蕨草：已枯死')
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.getByLabelText('战报效果')).not.toHaveTextContent(/伤害 0|HP|豁免/)
  view.rerender(<CombatLogEntry log={{ dice_result: { spell_name: '枯萎术', damage: 0, dice: {
    object_results: [{ ...wither, effect: 'damage', withered: false, damage: 0, damage_type: 'necrotic',
      hp_current: 100, hp_max: 100, save: { ability: 'con', total: 18, dc: 15, success: true } }],
  } } }} />)
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('体质豁免 18 / DC 15：成功')
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('坏死伤害 0')
})

it('updates only the public plant and shared physical HP without inventing a creature or overwriting unrelated object facts', () => {
  const state = { ...combat, plants: [{ ...combat.plants[0], id: 'crate', hp_current: 18, hp_max: 18 }] }
  const updated = applyEntityStateUpdate(state, { target_id: 'crate', target_kind: 'plant', hp_current: 2, withered: false })
  expect(updated.plants[0].hp_current).toBe(2)
  expect(updated.objects[0].hp_current).toBe(2)
  expect(updated.entities).toBe(state.entities)
  const withered = applyEntityStateUpdate(combat, { target_id: 'fern', target_kind: 'plant', withered: true })
  expect(withered.plants[0].withered).toBe(true)
  expect(withered.plants[0]).not.toHaveProperty('hp_current')
  expect(withered.objects).toBe(combat.objects)
})
