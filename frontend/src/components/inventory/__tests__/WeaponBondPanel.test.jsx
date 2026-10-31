import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import WeaponBondPanel from '../WeaponBondPanel'

const character = { equipment: { weapons: [
  { name: 'Dagger', instance_id: 'first' }, { name: 'Sword' }, { name: 'Dagger', quantity: 3 },
] }, class_resources: { weapon_bonds: [{ weapon_id: 'first', name: 'Dagger' }, { weapon_id: 'second', name: 'Sword' }] } }

describe('WeaponBondPanel', () => {
  it('does not start a second ritual or recall while a timed activity is waiting', () => {
    const onBind = vi.fn(), onRecall = vi.fn()
    render(<WeaponBondPanel character={{ ...character,
      pending_activity_command: { activity: { kind: 'weapon_bond', remaining_seconds: 3552 } } }}
      onBind={onBind} onRecall={onRecall} />)
    expect(screen.getByRole('combobox', { name: '仪式武器' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '进行仪式（1小时）' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '随下次休息绑定' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '召回绑定武器 1 Dagger' }))
    expect(onBind).not.toHaveBeenCalled()
    expect(onRecall).not.toHaveBeenCalled()
  })

  it('requires replacing a full bond slot and distinguishes matching weapon names', () => {
    const onBind = vi.fn()
    render(<WeaponBondPanel character={character} onBind={onBind} onRecall={vi.fn()} />)
    expect(screen.getByRole('button', { name: '进行仪式（1小时）' })).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox', { name: '仪式武器' }), { target: { value: '2' } })
    expect(screen.getByRole('button', { name: '进行仪式（1小时）' })).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox', { name: '替换旧绑定' }), { target: { value: 'second' } })
    fireEvent.click(screen.getByRole('button', { name: '随下次休息绑定' }))
    expect(onBind).toHaveBeenCalledWith({ item_name: 'Dagger', item_index: 1, mode: 'during_rest', replace_weapon_id: 'second' })
  })

  it('recalls by physical identity and blocks rituals while combat is active', () => {
    const onRecall = vi.fn()
    const props = { character, onBind: vi.fn(), onRecall }
    const { rerender } = render(<WeaponBondPanel {...props} />)
    fireEvent.click(screen.getByRole('button', { name: '召回绑定武器 2 Sword' }))
    expect(onRecall).toHaveBeenCalledWith('second')
    rerender(<WeaponBondPanel {...props} disabled />)
    expect(screen.getByRole('button', { name: '召回绑定武器 2 Sword' })).toBeDisabled()
    expect(screen.getByRole('combobox', { name: '仪式武器' })).toBeDisabled()
  })
})
