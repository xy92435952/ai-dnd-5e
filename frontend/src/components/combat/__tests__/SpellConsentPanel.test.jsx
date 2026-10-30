import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import SpellConsentPanel from '../SpellConsentPanel'
import SpellModal from '../SpellModal'

const item = { id: 'consent', spell_id: '5e_2014:spell:stoneskin', caster_id: 'caster', target_id: 'target',
  caster_name: '法师', target_name: '战士', status: 'pending', version: 1, can_decide: true }
const spell = { name: '石皮', name_en: 'Stoneskin', level: 4, type: 'utility', casting_time: 'action',
  range: 'Touch', target_type: 'ally', requires_target: true }
const combat = { combat_id: 'combat', spell_consents: [],
  entities: { caster: { id: 'caster', hp_current: 30 }, target: { id: 'target', name: '战士', hp_current: 40 } } }

describe('explicit willingness', () => {
  it('shows target decisions, sends a versioned choice and supports revocation', () => {
    const command = { execute: vi.fn() }
    const { rerender } = render(<SpellConsentPanel combat={{ spell_consents: [item] }} command={command} />)
    expect(screen.getByText(/不会自动施法/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '本场战斗内允许' }))
    expect(command.execute).toHaveBeenCalledWith({ caster_id: 'caster', target_id: 'target', action: 'accept', expected_version: 1 })
    fireEvent.click(screen.getByRole('button', { name: '拒绝' }))
    expect(command.execute).toHaveBeenLastCalledWith(expect.objectContaining({ action: 'decline' }))
    rerender(<SpellConsentPanel combat={{ spell_consents: [{ ...item, status: 'accepted', version: 2 }] }} command={command} />)
    fireEvent.click(screen.getByRole('button', { name: '撤回同意' }))
    expect(command.execute).toHaveBeenLastCalledWith(expect.objectContaining({ action: 'revoke', expected_version: 2 }))
  })

  it('never offers another controller a decision and keeps pending recovery accessible', () => {
    const command = { execute: vi.fn(), needsRecovery: true, error: '网络中断' }
    render(<SpellConsentPanel combat={{ spell_consents: [{ ...item, can_decide: false }] }} command={command} />)
    expect(screen.queryByRole('button', { name: '本场战斗内允许' })).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('网络中断')
    fireEvent.click(screen.getByRole('button', { name: '确认上次意愿操作' }))
    expect(command.execute).toHaveBeenCalledWith()
  })

  it('requires consent for cast and Ready, requests explicitly, and never casts on acceptance', async () => {
    const command = { execute: vi.fn() }
    const props = { spells: [spell], slots: { '4th': 2 }, quickPick: spell.name, playerId: 'caster',
      selectedTarget: 'target', combat, consentCommand: command, onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} />)
    expect(await screen.findByRole('button', { name: '施放【石皮】' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '准备【石皮】' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '请求目标同意' }))
    expect(command.execute).toHaveBeenCalledWith({ caster_id: 'caster', target_id: 'target', action: 'request', expected_version: 0 })
    rerender(<SpellModal {...props} combat={{ ...combat, spell_consents: [{ ...item, status: 'accepted' }] }} />)
    expect(screen.getByRole('button', { name: '施放【石皮】' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '准备【石皮】' })).toBeEnabled()
    expect(props.onCast).not.toHaveBeenCalled()
    expect(props.onReady).not.toHaveBeenCalled()
    rerender(<SpellModal {...props} combat={{ ...combat, spell_consents: [{ ...item, status: 'revoked' }] }} />)
    expect(screen.getByRole('button', { name: '施放【石皮】' })).toBeDisabled()
  })

  it('does not bypass the unsupported catalog or demand a self-target grant', async () => {
    const props = { slots: { '4th': 2 }, quickPick: spell.name, playerId: 'caster', selectedTarget: 'caster',
      combat, onCast: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} spells={[spell]} />)
    expect(await screen.findByRole('button', { name: '施放【石皮】' })).toBeEnabled()
    rerender(<SpellModal {...props} selectedTarget="target" spells={[{ ...spell,
      support: { combat_mode: 'unavailable', summary: '内部验收' } }]} />)
    expect(screen.getByRole('button', { name: '施放【石皮】' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '请求目标同意' })).not.toBeInTheDocument()
  })

  it('requests an NPC decision, permits a recorded grant and re-requests an expired version', async () => {
    const npcCombat = { ...combat, entities: { ...combat.entities,
      target: { ...combat.entities.target, name: '守卫', is_enemy: true } } }
    const command = { execute: vi.fn() }
    const props = { spells: [spell], slots: { '4th': 2 }, quickPick: spell.name, playerId: 'caster',
      selectedTarget: 'target', combat: npcCombat, consentCommand: command, onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} />)
    expect(await screen.findByRole('button', { name: '施放【石皮】' })).toBeDisabled()
    expect(screen.getByText(/该生物会自行决定是否接受/)).toBeInTheDocument()
    expect(screen.queryByText('目标不匹配')).not.toBeInTheDocument()
    expect(screen.getByText('自愿生物')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '请求目标同意' }))
    expect(command.execute).toHaveBeenLastCalledWith(expect.objectContaining({ target_id: 'target', expected_version: 0 }))
    rerender(<SpellModal {...props} combat={{ ...npcCombat, spell_consents: [{ ...item, status: 'accepted', can_decide: false }] }} />)
    expect(screen.getByRole('button', { name: '施放【石皮】' })).toBeEnabled()
    expect(screen.getByRole('button', { name: '准备【石皮】' })).toBeEnabled()
    expect(props.onCast).not.toHaveBeenCalled()
    rerender(<SpellModal {...props} combat={{ ...npcCombat, spell_consents: [{ ...item, status: 'expired', can_decide: false, version: 3 }] }} />)
    expect(screen.getByRole('button', { name: '施放【石皮】' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '请求目标同意' }))
    expect(command.execute).toHaveBeenLastCalledWith(expect.objectContaining({ action: 'request', expected_version: 3 }))
  })

  it('shows an NPC refusal without giving the requesting player an override', () => {
    render(<SpellConsentPanel combat={{ spell_consents: [{ ...item, target_name: '守卫', status: 'declined', can_decide: false }] }}
      command={{ execute: vi.fn() }} />)
    expect(screen.getByText(/法师 → 守卫.*目标已拒绝/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '本场战斗内允许' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '撤回同意' })).not.toBeInTheDocument()
  })
})
