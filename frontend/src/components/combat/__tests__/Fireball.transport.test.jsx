import { useRef, useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { useCombatPageActions } from '../../../hooks/useCombatPageActions'
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import SpellModal from '../SpellModal'

const spell = { name: '火球术', name_en: 'Fireball', level: 3, type: 'damage', casting_time: 'action',
  aoe: true, range: 30, save: 'dex', damage_dice: '8d6', damage_type: 'fire', half_on_save: true,
  upcast_dice: '1d6', desc: '20尺半径火球，敏捷豁免成功伤害减半。' }
const candidateSpell = { ...spell, fireball_spread_rule: 'radius_only' }
const combat = { combat_id: 'fireball-combat', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'caster' }], turn_states: { caster: {} }, grid_data: {},
  entities: { caster: { id: 'caster', name: '法师', hp_current: 30 },
    ward: { id: 'ward', name: '移动同伴', hp_current: 30 },
    other: { id: 'other', name: '另一生物', hp_current: 30 } },
  entity_positions: { caster: { x: 5, y: 5 }, ward: { x: 6, y: 5 }, other: { x: 7, y: 5 } } }
const noop = () => {}
function Dialog({ selectedTarget = 'ward', point = null, onReady, onCast, value = spell }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const processingRef = useRef(false)
  const common = { sessionId: 'fireball-session', playerId: 'caster', selectedTarget, combat,
    isProcessing: busy, processingRef, canActThisTurn: true, setIsProcessing: setBusy, setError, addLog: noop }
  const actions = useCombatPageActions({ ...common, onLoadCombat: async () => ({ combat }) })
  const flow = useCombatSpellFlow({ ...common, isMultiplayer: true, playerSpellSlots: { '3rd': 2 },
    setSpellModalOpen: noop, setTurnState: noop, setCombat: noop, setPlayerSpellSlots: noop,
    setClassResources: noop, setSelectedTarget: noop, setCombatOver: noop, loadCombatSnapshot: async () => {} })
  return <><p role="alert">{error}</p>{actions.checkNeedsRecovery &&
    <button onClick={actions.handleRecoverCheck}>恢复原准备</button>}
    <SpellModal spells={[value]} slots={{ '3rd': 2 }} quickPick={value.name}
      combat={combat} playerId="caster" selectedTarget={selectedTarget} aoeHover={point}
      onCast={onCast || flow.handleCastSpell} onReady={onReady || actions.handleReadySpell} onClose={noop} />
  </>
}
beforeEach(() => { post.mockReset(); sessionStorage.clear() })
afterEach(() => { cleanup(); sessionStorage.clear() })

it('locks a requested Fireball point independently of its moving Ready trigger and keeps ordinary placement', async () => {
  const ready = vi.fn(), cast = vi.fn()
  const view = render(<Dialog value={candidateSpell} onReady={ready} onCast={cast} />)
  const button = await screen.findByRole('button', { name: '准备【火球术】' })
  expect(button).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '空格 5,6 · 5 尺' }))
  view.rerender(<Dialog value={candidateSpell} onReady={ready} onCast={cast} point="7_5" />)
  expect(button).toBeEnabled()
  const notice = screen.getByLabelText('准备所选法术')
  expect(notice).toHaveTextContent('保存所选爆点 (5, 6)')
  expect(notice).toHaveTextContent('移动生物只是触发者')
  expect(notice).toHaveTextContent('动作和一个所选环级法术位')
  expect(notice).toHaveTextContent('开始专注')
  expect(notice).toHaveTextContent('触发时消耗反应')
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('预估生物')
  fireEvent.click(button)
  expect(ready).toHaveBeenCalledWith(candidateSpell, 3, 'ward', { aoe_center: '5_6' })
  fireEvent.click(screen.getByRole('button', { name: '施放【火球术】' }))
  expect(cast).toHaveBeenCalledWith(candidateSpell, 3, { aoe_center: '5_6' })
  view.unmount()
  const unsupportedArea = { name: '油腻术', name_en: 'Grease', level: 1, type: 'control',
    casting_time: 'action', range: 60, aoe: true }
  render(<Dialog value={unsupportedArea} point="7_5" />)
  expect(await screen.findByRole('button', { name: '准备【油腻术】' })).toBeDisabled()
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('当前准备法术使用单个触发目标')
})

it('recovers the same paid-intent Ready point and trigger through modal page check and HTTP serializer', async () => {
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({ narration: '准备完成' })
  const first = render(<Dialog value={candidateSpell} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,6 · 5 尺' }))
  fireEvent.click(screen.getByRole('button', { name: '准备【火球术】' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0]).toEqual(['/game/combat/fireball-session/ready-action', expect.objectContaining({
    entity_id: 'caster', target_id: 'ward', action_type: 'spell', spell_name: '火球术', spell_level: 3,
    aoe_center: '5_6', request_id: expect.any(String), expected_turn_token: '1:0:caster' })])
  expect(post.mock.calls[0][1]).not.toHaveProperty('aoe_direction')
  first.unmount()
  render(<Dialog value={candidateSpell} selectedTarget="other" point="7_5" />)
  fireEvent.click(await screen.findByRole('button', { name: '恢复原准备' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
})

it('keeps the existing ordinary Fireball request and original retry point without adding new geometry fields', async () => {
  post.mockRejectedValueOnce(new Error('Network Error'))
    .mockResolvedValueOnce({ pending_spell_id: 'original-fireball', spell_name: spell.name })
    .mockResolvedValueOnce({ action: 'reaction_prompt' })
  const first = render(<Dialog point="5_6" />)
  fireEvent.click(await screen.findByRole('button', { name: '施放【火球术】' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0][1]).toMatchObject({ aoe_center: '5_6', spell_name: spell.name, spell_level: 3 })
  expect(post.mock.calls[0][1]).not.toHaveProperty('area_include_origin')
  expect(post.mock.calls[0][1]).not.toHaveProperty('area_face_offset_ft')
  first.unmount()
  render(<Dialog selectedTarget="other" point="7_5" />)
  fireEvent.click(await screen.findByRole('button', { name: '施放【火球术】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
  expect(post.mock.calls[2][1]).toEqual({ pending_spell_id: 'original-fireball' })
})
