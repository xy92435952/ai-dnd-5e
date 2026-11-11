import { useRef, useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import { useCombatPageActions } from '../../../hooks/useCombatPageActions'
import SpellModal from '../SpellModal'

const bolt = { name: '火焰射线', name_en: 'Fire Bolt', level: 0, type: 'damage', range: 24, damage_dice: '1d10' }
const other = { name: '霜能射线', name_en: 'Ray of Frost', level: 0, type: 'damage', range: 12 }
const combat = { combat_id: 'fire-bolt-combat', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'caster' }], turn_states: { caster: {} },
  entities: { caster: { id: 'caster', hp_current: 30 }, ward: { id: 'ward', name: '移动同伴', hp_current: 30 } },
  entity_positions: { caster: { x: 1, y: 1 }, ward: { x: 5, y: 1 } },
  objects: [{ id: 'crate', name: '木箱', hp_current: 10, hp_max: 10, burning: false, position: { x: 4, y: 1 } },
    { id: 'ruin', name: '碎裂瓶', hp_current: 0, hp_max: 2, burning: false, position: { x: 3, y: 1 } },
    { id: 'far', name: '远处木门', hp_current: 18, hp_max: 18, burning: true, position: { x: 26, y: 1 } }] }
const noop = () => {}
function RealDialog({ spell = bolt, state = combat }) {
  const [open, setOpen] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const processingRef = useRef(false)
  const deps = { sessionId: 'fire-bolt-session', playerId: 'caster', selectedTarget: 'ward', combat: state,
    canActThisTurn: true, isProcessing: busy, processingRef, setIsProcessing: setBusy,
    setError, setCombat: noop, setTurnState: noop, setPlayerSpellSlots: noop, setClassResources: noop,
    setSpellModalOpen: setOpen, setSelectedTarget: noop, setCombatOver: noop, addLog: noop,
    showDice: noop, onLoadCombat: async () => {}, loadCombatSnapshot: async () => {} }
  const flow = useCombatSpellFlow(deps)
  const actions = useCombatPageActions(deps)
  return <><p role="alert">{error}</p>{actions.checkNeedsRecovery && <button onClick={actions.handleRecoverCheck}>恢复准备</button>}
    {open && <SpellModal spells={[spell]} cantrips={[spell.name]} quickPick={spell.name} combat={state}
      playerId="caster" selectedTarget="ward" onCast={flow.handleCastSpell} onReady={actions.handleReadySpell}
      onClose={() => setOpen(false)} />}</>
}
beforeEach(() => { post.mockReset(); sessionStorage.clear() })
afterEach(() => { cleanup(); sessionStorage.clear() })

it('transports the selected Fire Bolt object and retains the original target on lost preparation', async () => {
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({ pending_spell_id: 'original-bolt' })
    .mockResolvedValueOnce({ action: 'reaction_prompt' })
  const first = render(<RealDialog />)
  fireEvent.change(await screen.findByLabelText('火焰射线攻击目标'), { target: { value: 'crate' } })
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('木箱')
  fireEvent.click(screen.getByRole('button', { name: '施放【火焰射线】' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0]).toEqual(['/game/combat/fire-bolt-session/spell-roll', expect.objectContaining({
    caster_id: 'caster', target_id: 'crate', target_ids: ['crate'], request_id: expect.any(String) })])
  first.unmount()
  render(<RealDialog />) // Current creature is selected, but recovery keeps the object.
  fireEvent.click(await screen.findByRole('button', { name: '施放【火焰射线】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
})

it('transports a separate Ready object through real page/check/client and replays the same declaration', async () => {
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({ narration: '准备完成' })
  const first = render(<RealDialog />)
  fireEvent.change(await screen.findByLabelText('火焰射线攻击目标'), { target: { value: 'crate' } })
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('木箱')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('移动同伴')
  fireEvent.click(screen.getByRole('button', { name: '准备【火焰射线】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0]).toEqual(['/game/combat/fire-bolt-session/ready-action', expect.objectContaining({
    entity_id: 'caster', target_id: 'ward', spell_target_id: 'crate', action_type: 'spell', spell_level: 0 })])
  first.unmount()
  render(<RealDialog />)
  fireEvent.click(await screen.findByRole('button', { name: '恢复准备' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
})

it('keeps object choice scoped to Fire Bolt, rejects stale/destroyed/far objects and can switch back to a creature', async () => {
  post.mockResolvedValue({ narration: '准备完成' })
  const view = render(<RealDialog />)
  const picker = await screen.findByLabelText('火焰射线攻击目标')
  fireEvent.change(picker, { target: { value: 'far' } })
  expect(screen.getByRole('button', { name: '施放【火焰射线】' })).toBeDisabled()
  fireEvent.change(picker, { target: { value: 'ruin' } })
  expect(screen.getByRole('button', { name: '施放【火焰射线】' })).toBeDisabled()
  fireEvent.change(picker, { target: { value: 'crate' } })
  view.rerender(<RealDialog state={{ ...combat, objects: [] }} />)
  expect(screen.getByRole('button', { name: '施放【火焰射线】' })).toBeDisabled()
  view.rerender(<RealDialog />)
  fireEvent.change(screen.getByLabelText('火焰射线攻击目标'), { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: '准备【火焰射线】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1].target_id).toBe('ward')
  expect(post.mock.calls[0][1]).not.toHaveProperty('spell_target_id')
  view.unmount()
  render(<RealDialog spell={other} />)
  await screen.findByRole('button', { name: '准备【霜能射线】' })
  expect(screen.queryByLabelText('火焰射线攻击目标')).not.toBeInTheDocument()
})

it('blocks an overhead object beyond 120 feet before transport and permits the saved altitude boundary', async () => {
  const airborne = z => ({ ...combat,
    entity_positions: { ...combat.entity_positions, caster: { x: 1, y: 1, z: 20 } },
    objects: [{ ...combat.objects[0], name: '悬空木箱', position: { x: 1, y: 1, z } }] })
  const view = render(<RealDialog state={airborne(145)} />)
  fireEvent.change(await screen.findByLabelText('火焰射线攻击目标'), { target: { value: 'crate' } })
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('悬空木箱')
  expect(screen.getByRole('button', { name: '施放【火焰射线】' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '施放【火焰射线】' }))
  expect(post).not.toHaveBeenCalled()
  view.rerender(<RealDialog state={airborne(140)} />)
  expect(screen.getByRole('button', { name: '施放【火焰射线】' })).toBeEnabled()
})

it('shows the selected object on the Fire Bolt card without borrowing the moving creature defense', async () => {
  const describedBolt = { ...bolt, desc: '投掷一束火焰能量，需法术攻击检定命中目标，造成火焰伤害。' }
  const state = { ...combat, entities: { ...combat.entities,
    caster: { ...combat.entities.caster, derived: { spell_attack_bonus: 7 } },
    ward: { ...combat.entities.ward, derived: { ac: 16 } } } }
  render(<SpellModal spells={[describedBolt, other]} cantrips={[bolt.name, other.name]} quickPick={bolt.name}
    combat={state} playerId="caster" selectedTarget="ward" onCast={noop} onReady={noop} onClose={noop} />)
  const picker = await screen.findByLabelText('火焰射线攻击目标')
  fireEvent.change(picker, { target: { value: 'crate' } })
  const card = screen.getByRole('option', { name: '已选择 火焰射线' })
  const target = within(card).getByRole('list', { name: '目标适配 火焰射线' })
  expect(target).toHaveTextContent('木箱')
  expect(target).not.toHaveTextContent(/移动同伴|AC|命中.*%/)
  expect(screen.getByRole('list', { name: '目标适配 霜能射线' })).toHaveTextContent('移动同伴')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('移动同伴')
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('木箱')
  fireEvent.change(picker, { target: { value: '' } })
  expect(target).toHaveTextContent('移动同伴')
  expect(target).toHaveTextContent('AC 16')
})
