import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MageArmorPanel from '../MageArmorPanel'
import InventoryPanel from '../InventoryPanel'
import { charactersApi } from '../../../api/client'

vi.mock('../../../api/client', () => ({ charactersApi: {
  mageArmorOptions: vi.fn(), mageArmor: vi.fn(), pendingCommand: vi.fn(), recoverCommand: vi.fn(),
} }))

const character = { id: 'caster', session_id: 'session', name: 'Mage', equipment: {},
  command_context: { expected_session_revision: 2 } }
const base = { can_cast: true, targets: [{ id: 'caster', name: 'Mage', ac: 13 },
  { id: 'ally', name: 'Ally', ac: 11 }, { id: 'armored', name: 'Knight', ac: 18, reason: '正在穿戴护甲' }],
  resources: [{ level: 1, label: '1 环法术位', remaining: 2 }, { level: 2, label: '2 环法术位', remaining: 1 }],
  effects: [{ target_id: 'ally', name: 'Ally', effect_id: 'cast-1', duration_rounds: 4800 }],
  description: '触及目标，持续8小时。', combat_active: false }

beforeEach(() => {
  vi.resetAllMocks()
  charactersApi.mageArmorOptions.mockResolvedValue(base)
})

describe('MageArmorPanel', () => {
  it('selects a party target and slot, and binds dismissal to its original effect', async () => {
    const onCommand = vi.fn()
    render(<MageArmorPanel character={character} onCommand={onCommand} />)
    await screen.findByRole('button', { name: '施放魔法护甲' })
    fireEvent.change(screen.getByRole('combobox', { name: '魔法护甲目标' }), { target: { value: 'ally' } })
    fireEvent.change(screen.getByRole('combobox', { name: '魔法护甲施法资源' }), { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: '施放魔法护甲' }))
    expect(onCommand).toHaveBeenCalledWith({ operation: 'cast', target_id: 'ally', spell_level: 2 })
    fireEvent.click(screen.getByRole('button', { name: '解除 Ally 的魔法护甲（一个动作）' }))
    expect(onCommand).toHaveBeenLastCalledWith({ operation: 'dismiss', target_id: 'ally', effect_id: 'cast-1' })
    expect(screen.getByRole('option', { name: /Knight/ })).toBeDisabled()
    expect(screen.getByText(/魔法护甲 \(8 小时\)/)).toBeInTheDocument()
  })
  it('keeps dismissal after the caster unlearns the spell and blocks off-turn controls', async () => {
    charactersApi.mageArmorOptions.mockResolvedValue({ ...base, can_cast: false, disabled_reason: '请等待自己的回合' })
    render(<MageArmorPanel character={character} onCommand={vi.fn()} />)
    expect(await screen.findByRole('button', { name: /解除 Ally/ })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '施放魔法护甲' })).not.toBeInTheDocument()
    expect(screen.getByText('请等待自己的回合')).toBeInTheDocument()
  })
  it('routes battle casting back to the spell panel while allowing an action to dismiss', async () => {
    charactersApi.mageArmorOptions.mockResolvedValue({ ...base, combat_active: true, cast_reason: '战斗中请使用施法面板' })
    render(<MageArmorPanel character={character} onCommand={vi.fn()} />)
    expect(await screen.findByRole('button', { name: '施放魔法护甲' })).toBeDisabled()
    expect(screen.getByRole('button', { name: /解除 Ally/ })).not.toBeDisabled()
  })
  it('explains when the main action has already been used', async () => {
    charactersApi.mageArmorOptions.mockResolvedValue({ ...base, can_cast: false, dismiss_reason: '当前动作已经使用' })
    render(<MageArmorPanel character={character} onCommand={vi.fn()} />)
    expect(await screen.findByRole('button', { name: /解除 Ally/ })).toBeDisabled()
    expect(screen.getByText('当前动作已经使用')).toBeInTheDocument()
  })
  it('hides unsupported cast choices and retries a failed read without spending resources', async () => {
    charactersApi.mageArmorOptions.mockRejectedValueOnce(new Error('网络暂时中断'))
      .mockResolvedValueOnce({ ...base, resources: [], effects: [] })
    const onCommand = vi.fn()
    render(<MageArmorPanel character={character} onCommand={onCommand} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('网络暂时中断')
    fireEvent.click(screen.getByRole('button', { name: '刷新护甲效果' }))
    expect(await screen.findByRole('button', { name: '施放魔法护甲' })).toBeDisabled()
    expect(onCommand).not.toHaveBeenCalled()
  })
  it('ignores an options response from the previously selected character', async () => {
    let resolveOld
    charactersApi.mageArmorOptions.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockResolvedValueOnce({ ...base, can_cast: false, effects: [] })
    const { rerender } = render(<MageArmorPanel character={character} onCommand={vi.fn()} />)
    rerender(<MageArmorPanel character={{ ...character, id: 'new-caster' }} onCommand={vi.fn()} />)
    await waitFor(() => expect(charactersApi.mageArmorOptions).toHaveBeenCalledWith('new-caster'))
    await act(async () => resolveOld(base))
    expect(screen.queryByRole('region', { name: '魔法护甲施放与解除' })).not.toBeInTheDocument()
  })
  it('uses the persisted character command from the real inventory entry and refreshes the character', async () => {
    const changed = vi.fn()
    const snapshot = { ...character, derived: { ac: 16 }, conditions: ['mage_armor'] }
    let finish
    charactersApi.mageArmor.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    render(<InventoryPanel character={character} onCharacterChange={changed} />)
    const cast = await screen.findByRole('button', { name: '施放魔法护甲' })
    fireEvent.click(cast)
    fireEvent.click(cast)
    expect(charactersApi.mageArmor).toHaveBeenCalledTimes(1)
    expect(charactersApi.mageArmor).toHaveBeenCalledWith('caster', { operation: 'cast', target_id: 'caster', spell_level: 1 })
    await act(async () => finish({ character_snapshot: snapshot, narration: '防护生效' }))
    expect(changed).toHaveBeenCalledWith(snapshot)
    expect(await screen.findByText('防护生效')).toBeInTheDocument()
  })
})
