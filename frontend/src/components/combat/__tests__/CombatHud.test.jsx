import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import CombatHud from '../CombatHud'

const player = {
  id: 'hero-1',
  name: 'Alden',
  char_class: 'Fighter',
  hp_current: 12,
  hp_max: 12,
  derived: {
    hp_max: 12,
    ac: 16,
    initiative: 2,
    spell_slots_max: { '1st': 2 },
  },
  equipment: {
    weapons: [],
    gear: [],
  },
}

function renderHud(overrides = {}) {
  const props = {
    session: {
      session_id: 'sess-1',
      player,
      companions: [],
    },
    playerClass: 'Fighter',
    playerSubclass: '',
    playerLevel: 3,
    turnState: {
      action_used: false,
      bonus_action_used: false,
      reaction_used: false,
      movement_used: 1,
      movement_max: 6,
    },
    skillBar: [
      { k: 'dodge', label: 'Dodge', glyph: 'D', cost: 'Action', key: '1', kind: 'action', available: true },
    ],
    selectedTarget: null,
    entities: {},
    prediction: null,
    logs: [{ role: 'dm', content: 'Round begins.' }],
    logsEndRef: { current: null },
    playerSpellSlots: { '1st': 2 },
    controlledCharacter: player,
    isProcessing: false,
    isPlayerTurn: true,
    syncBlocked: false,
    moveMode: false,
    isRanged: false,
    selectedWeaponName: '',
    onSessionChange: vi.fn(),
    onTurnStateChange: vi.fn(),
    onError: vi.fn(),
    onSkillClick: vi.fn(),
    onDeathSave: vi.fn(),
    onEndTurn: vi.fn(),
    onToggleMove: vi.fn(),
    onToggleRanged: vi.fn(),
    onSelectedWeaponChange: vi.fn(),
    onOpenCharacter: vi.fn(),
    onReturnAdventure: vi.fn(),
    onForceEndCombat: vi.fn(),
    ...overrides,
  }
  const result = render(<CombatHud {...props} />)
  return { ...result, props }
}

describe('CombatHud', () => {
  it('passes current battle positions to the class-feature destination picker', async () => {
    const { props } = renderHud({
      combat: { entity_positions: { 'hero-1': { x: 5, y: 5 } }, grid_data: {} },
      turnState: { action_surge_used_this_turn: true },
      skillBar: [{ k: 'arcane_charge', label: '奥能冲锋', available: true, kind: 'free', requires_destination: true }],
    })
    fireEvent.click(screen.getByRole('button', { name: /^奥能冲锋：/ }))
    fireEvent.click(screen.getByRole('button', { name: '空格 5,6 · 5 尺' }))
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：奥能冲锋' })))
    expect(props.onSkillClick).toHaveBeenCalledWith(expect.objectContaining({ destination: '5_6' }))
  })
  it('exposes responsive HUD regions while preserving command clicks', async () => {
    const { container, props } = renderHud()

    const hud = screen.getByRole('region', { name: 'Combat command HUD' })
    expect(hud).toHaveClass('combat-hud')
    expect(container.querySelector('.combat-hud-left')).toBeTruthy()
    expect(container.querySelector('.combat-hud-center')).toBeTruthy()
    expect(container.querySelector('.combat-hud-right')).toBeTruthy()
    expect(container.querySelector('.combat-intent-summary')).toBeTruthy()
    expect(container.querySelector('.combat-turn-controls')).toBeTruthy()
    expect(container.querySelector('.combat-turn-action-grid')).toBeTruthy()

    fireEvent.click(container.querySelector('.slot-key.action'))
    expect(props.onSkillClick).not.toHaveBeenCalled()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：Dodge' })))
    fireEvent.click(container.querySelector('.end-turn-mega'))
    fireEvent.click(screen.getByRole('button', { name: '确认结束回合' }))

    expect(props.onSkillClick).toHaveBeenCalledWith(expect.objectContaining({ k: 'dodge' }))
    expect(props.onEndTurn).toHaveBeenCalledTimes(1)
  })
  it('clears an unconfirmed selection when the authoritative turn changes', () => {
    const { props, rerender } = renderHud({ combat: { round_number: 1, current_turn_index: 0 } })
    fireEvent.click(screen.getByRole('button', { name: /^Dodge：/ }))
    expect(screen.getByRole('button', { name: '继续：Dodge' })).toBeInTheDocument()
    rerender(<CombatHud {...props} combat={{ round_number: 1, current_turn_index: 1 }} isPlayerTurn={false} />)
    expect(screen.queryByRole('button', { name: '继续：Dodge' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('list', { name: '本回合资源' })).toHaveLength(1)
    expect(props.onSkillClick).not.toHaveBeenCalled()
  })

})
