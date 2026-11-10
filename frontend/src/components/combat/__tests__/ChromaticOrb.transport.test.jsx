import { useRef, useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
}) } }))
import { gameApi } from '../../../api/client'
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import CombatOverlays from '../CombatOverlays'

const spell = { name: '繁彩球', name_en: 'Chromatic Orb', level: 1, type: 'damage', range: 18,
  damage_dice: '3d8' }
const combat = { combat_id: 'orb-transport', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'caster' }], turn_states: { caster: {} },
  entities: { caster: { id: 'caster', hp_current: 30 }, ward: { id: 'ward', name: '同伴', hp_current: 30 } },
  entity_positions: { caster: { x: 1, y: 1 }, ward: { x: 5, y: 1 } } }
const noop = () => {}
function RealSpellDialog() {
  const [open, setOpen] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const processingRef = useRef(false)
  const flow = useCombatSpellFlow({ sessionId: 'orb-session', playerId: 'caster', selectedTarget: 'ward',
    isMultiplayer: true, combat, isProcessing: busy, processingRef, playerSpellSlots: { '1st': 2 },
    setIsProcessing: setBusy, setSpellModalOpen: setOpen, setError, setTurnState: noop, setCombat: noop,
    setPlayerSpellSlots: noop, setClassResources: noop, addLog: noop, setSelectedTarget: noop,
    setCombatOver: noop, loadCombatSnapshot: async () => {} })
  return <><p role="status">{error}</p><CombatOverlays spellModalOpen={open} spellQuickPick={spell.name}
    playerAvailableSpells={[spell]} playerCantrips={[]} playerSpellSlots={{ '1st': 2 }}
    playerId="caster" selectedTarget="ward" combat={combat} isProcessing={busy}
    onCastSpell={flow.handleCastSpell} onCloseSpell={() => setOpen(false)} /></>
}

beforeEach(() => { post.mockReset(); sessionStorage.clear() })
afterEach(() => { cleanup(); sessionStorage.clear() })

it('carries the actual dialog element through the real spell client and restores that same HTTP request', async () => {
  post.mockRejectedValueOnce(new Error('Network Error'))
    .mockResolvedValueOnce({ pending_spell_id: 'original-orb', spell_name: spell.name })
    .mockResolvedValueOnce({ action: 'reaction_prompt' })
  const first = render(<RealSpellDialog />)
  fireEvent.change(await screen.findByLabelText('繁彩球伤害类型'), { target: { value: 'cold' } })
  fireEvent.click(screen.getByRole('button', { name: '施放【繁彩球】' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Network Error'))
  expect(post).toHaveBeenCalledTimes(1)
  const original = post.mock.calls[0][1]
  expect(post.mock.calls[0][0]).toBe('/game/combat/orb-session/spell-roll')
  expect(original).toMatchObject({ spell_damage_type: 'cold', spell_name: spell.name, spell_level: 1,
    caster_id: 'caster', target_ids: ['ward'], request_id: expect.any(String), combat_id: combat.combat_id })
  first.unmount()
  render(<RealSpellDialog />)
  fireEvent.change(await screen.findByLabelText('繁彩球伤害类型'), { target: { value: 'fire' } })
  fireEvent.click(screen.getByRole('button', { name: '施放【繁彩球】' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
  expect(post.mock.calls[2]).toEqual(['/game/combat/orb-session/spell-confirm', { pending_spell_id: 'original-orb' }])
})

it('preserves the optional type in both spell transports without adding it to legacy requests', async () => {
  post.mockResolvedValue({})
  const intent = { request_id: 'original', combat_id: 'battle', caster_id: 'caster',
    spell_name: spell.name, spell_level: 1, target_ids: ['ward'], spell_damage_type: 'poison' }
  for (const send of [gameApi.spellRoll, gameApi.castSpell]) {
    await send('session', intent)
    expect(post.mock.calls.at(-1)[1]).toMatchObject({ spell_damage_type: 'poison', request_id: 'original' })
    await send('session', { ...intent, spell_name: '火焰射线', spell_damage_type: undefined })
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('spell_damage_type')
  }
})
