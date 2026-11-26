import { describe, expect, it, vi } from 'vitest'
import { createCombatSkillClickHandler, getCuttingWordsAbilityCheckOption } from '../combatSkillActions'

function makeHandler(overrides = {}) {
  const api = {
    combatAction: vi.fn().mockResolvedValue({}),
    grappleShove: vi.fn().mockResolvedValue({
      narration: 'Tester 推倒训练假人',
      turn_state: { action_used: true },
    }),
    grappleEscape: vi.fn().mockResolvedValue({
      narration: 'Tester 脱困成功',
      turn_state: { action_used: true },
    }),
    getCombat: vi.fn().mockResolvedValue({ current_turn_index: 0 }),
  }
  const fns = {
    getIsProcessing: vi.fn(() => false),
    getIsPlayerTurn: vi.fn(() => true),
    getSelectedTarget: vi.fn(() => 'enemy-1'),
    setError: vi.fn(),
    handleAttack: vi.fn(),
    setSpellModalOpen: vi.fn(),
    gameApi: api,
    sessionId: 'sess-1',
    setCombat: vi.fn(),
    loadCombatSnapshot: vi.fn(),
    setTurnState: vi.fn(),
    setClassResources: vi.fn(),
    addLog: vi.fn(),
    setHelpMode: vi.fn(),
    setSpellQuickPick: vi.fn(),
    handleDash: vi.fn(),
    handleDisengage: vi.fn(),
    handleDodge: vi.fn(),
    handleHealingPotion: vi.fn(),
    handleClassFeature: vi.fn(),
    handleCheckAction: vi.fn(),
    getTurnToken: vi.fn(() => '1:0:char-1'),
    ...overrides,
  }
  return {
    fns,
    api,
    handler: createCombatSkillClickHandler(fns),
  }
}

it('passes the chosen Arcane Charge destination into the recoverable class feature command', async () => {
  const { fns, handler } = makeHandler()
  await handler({ k: 'arcane_charge', destination: '5_6', available: true })
  expect(fns.handleClassFeature).toHaveBeenCalledWith('arcane_charge', { destination: '5_6' })
})

it('recalls the selected physical weapon through the recoverable command', async () => {
  const { fns, handler } = makeHandler()
  await handler({ k: 'weapon_recall', weapon_id: 'weapon-2', available: true })
  expect(fns.handleClassFeature).toHaveBeenCalledWith('weapon_recall', { weapon_id: 'weapon-2' })
})

describe('createCombatSkillClickHandler', () => {
  it('passes the selected push into the original shove command', async () => {
    const { handler, fns } = makeHandler()
    await handler({ k: 'shove', available: true, shove_type: 'push' })
    expect(fns.handleCheckAction).toHaveBeenCalledExactlyOnceWith({ kind: 'shove', targetId: 'enemy-1', shoveType: 'push' })
  })
  it('routes War Magic to one recoverable weapon attack', async () => {
    const { handler, fns } = makeHandler()
    await handler({ k: 'war_magic', available: true })
    expect(fns.handleAttack).toHaveBeenCalledWith({ useWarMagic: true })
    expect(fns.handleClassFeature).not.toHaveBeenCalled()
  })
  it('runs attacks only when a target is selected', async () => {
    const { handler, fns } = makeHandler({ getSelectedTarget: vi.fn(() => null) })

    await handler({ k: 'atk', available: true })

    expect(fns.setError).toHaveBeenCalledWith('请先选择目标')
    expect(fns.handleAttack).not.toHaveBeenCalled()
  })

  it('routes sneak attack through the normal attack flow', async () => {
    const { handler, fns } = makeHandler()

    await handler({ k: 'sneak', available: true })

    expect(fns.handleAttack).toHaveBeenCalledTimes(1)
    expect(fns.setSpellModalOpen).not.toHaveBeenCalled()
  })

  it('opens spell shortcuts with a matching quick pick', async () => {
    const { handler, fns } = makeHandler()

    await handler({ k: 'firebolt', available: true })
    await handler({ k: 'spell', available: true })

    expect(fns.setSpellQuickPick).toHaveBeenNthCalledWith(1, '火焰射线')
    expect(fns.setSpellQuickPick).toHaveBeenNthCalledWith(2, null)
    expect(fns.setSpellModalOpen).toHaveBeenCalledTimes(2)
    expect(fns.setSpellModalOpen).toHaveBeenCalledWith(true)
  })

  it('explains that Shield is a reaction instead of opening the active spell modal', async () => {
    const { handler, fns } = makeHandler()

    await handler({ k: 'shield', available: true })

    expect(fns.setError).toHaveBeenCalledWith('护盾术是反应法术，会在被攻击命中时自动提示')
    expect(fns.setSpellQuickPick).not.toHaveBeenCalled()
    expect(fns.setSpellModalOpen).not.toHaveBeenCalled()
  })

  it('routes class skill keys to existing class feature names', async () => {
    const { handler, fns } = makeHandler()

    await handler({ k: 'second_wind', available: true })
    await handler({ k: 'rage', available: true })
    await handler({ k: 'cunning_action_dash', available: true })
    await handler({ k: 'cunning_action_disengage', available: true })
    await handler({ k: 'cunning_action_hide', available: true })

    expect(fns.handleClassFeature).toHaveBeenNthCalledWith(1, 'second_wind')
    expect(fns.handleClassFeature).toHaveBeenNthCalledWith(2, 'rage')
    expect(fns.handleClassFeature).toHaveBeenNthCalledWith(3, 'cunning_action_dash')
    expect(fns.handleClassFeature).toHaveBeenNthCalledWith(4, 'cunning_action_disengage')
    expect(fns.handleClassFeature).toHaveBeenNthCalledWith(5, 'cunning_action_hide')
  })

  it('routes bardic inspiration with the selected target id', async () => {
    const { handler, fns } = makeHandler()

    await handler({ k: 'bardic_inspiration', available: true })

    expect(fns.handleClassFeature).toHaveBeenCalledWith('bardic_inspiration', { target_id: 'enemy-1' })
  })

  it('routes potion skills through the inventory use handler', async () => {
    const { handler, fns, api } = makeHandler()

    await handler({ k: 'pot_heal', available: true })

    expect(fns.handleHealingPotion).toHaveBeenCalledTimes(1)
    expect(api.combatAction).not.toHaveBeenCalled()
    expect(api.getCombat).not.toHaveBeenCalled()
  })

  it('delegates grapple, shove and escape to recoverable check commands', async () => {
    const { handler, fns, api } = makeHandler()
    await handler({ k: 'shove', available: true })
    await handler({ k: 'grapple', available: true })
    await handler({ k: 'grapple_escape', available: true })
    expect(fns.handleCheckAction).toHaveBeenNthCalledWith(1, { kind: 'shove', targetId: 'enemy-1' })
    expect(fns.handleCheckAction).toHaveBeenNthCalledWith(2, { kind: 'grapple', targetId: 'enemy-1' })
    expect(fns.handleCheckAction).toHaveBeenNthCalledWith(3, { kind: 'grapple_escape' })
    expect(api.combatAction).not.toHaveBeenCalled()
    expect(fns.setTurnState).not.toHaveBeenCalled()
    expect(fns.setClassResources).not.toHaveBeenCalled()
  })

  it('detects Cutting Words ability-check availability from a Lore Bard actor', () => {
    expect(getCuttingWordsAbilityCheckOption({
      char_class: 'Bard',
      subclass: 'Lore',
      level: 5,
      class_resources: { bardic_inspiration_remaining: 1 },
      derived: { subclass_effects: { inspiration_die: 'd8', cutting_words: true } },
    })).toEqual({ die: 'd8', faces: 8 })
  })

  it('hides Cutting Words ability-check spending after the reaction is used', () => {
    expect(getCuttingWordsAbilityCheckOption({
      char_class: 'Bard',
      subclass: 'Lore',
      level: 5,
      class_resources: { bardic_inspiration_remaining: 1 },
      derived: { subclass_effects: { inspiration_die: 'd8', cutting_words: true } },
      turn_state: { reaction_used: true },
    })).toBeNull()
  })

  it('routes offhand attacks through the shared recoverable attack flow', async () => {
    const { handler, fns, api } = makeHandler()
    await handler({ k: 'off_attack', available: true })
    expect(fns.handleAttack).toHaveBeenCalledWith({ isOffhand: true })
    expect(api.combatAction).not.toHaveBeenCalled()
    expect(fns.setTurnState).not.toHaveBeenCalled()
  })

  it('requires a selected target before shove or grapple', async () => {
    const { handler, fns, api } = makeHandler({ getSelectedTarget: vi.fn(() => null) })

    await handler({ k: 'shove', available: true })
    await handler({ k: 'grapple', available: true })

    expect(fns.setError).toHaveBeenCalledTimes(2)
    expect(fns.setError).toHaveBeenCalledWith('请先选择目标')
    expect(api.grappleShove).not.toHaveBeenCalled()
  })

  it('requires a selected target before offhand attack', async () => {
    const { handler, fns, api } = makeHandler({ getSelectedTarget: vi.fn(() => null) })

    await handler({ k: 'off_attack', available: true })

    expect(fns.setError).toHaveBeenCalledWith('请先选择目标')
    expect(api.combatAction).not.toHaveBeenCalled()
    expect(api.getCombat).not.toHaveBeenCalled()
  })

  it('reports computed unavailable reasons before routing a skill', async () => {
    const { handler, fns, api } = makeHandler({
      getUnavailableReason: vi.fn(() => '本回合动作已使用'),
    })

    await handler({ k: 'dodge', available: true })

    expect(fns.setError).toHaveBeenCalledWith('本回合动作已使用')
    expect(fns.handleDodge).not.toHaveBeenCalled()
    expect(api.combatAction).not.toHaveBeenCalled()
  })
})
