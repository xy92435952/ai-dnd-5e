import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { charactersApi } from '../../../api/client'
import CombatQuickInventory from '../CombatQuickInventory'

vi.mock('../../../api/client', () => ({
  charactersApi: {
    useItem: vi.fn(),
    changeHeldItem: vi.fn(),
    changeHolySymbol: vi.fn(),
    changeWeaponGrip: vi.fn(),
    pickupGroundItem: vi.fn(),
    pendingCommand: vi.fn(() => null),
    recoverCommand: vi.fn(),
  },
}))

beforeEach(() => {
    vi.clearAllMocks()
    charactersApi.pendingCommand.mockReturnValue(null)
  })

describe('CombatQuickInventory', () => {
  it('wears a symbol with the actual combat cost and refreshes after success', async () => {
    const symbol = { name: 'Holy Symbol', instance_id: 'symbol' }
    const onRefresh = vi.fn().mockResolvedValue({})
    charactersApi.changeHolySymbol.mockResolvedValue({ narration: '已佩戴圣徽' })
    render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { gear: [symbol] } } }}
      combat={{ combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'hero' }] }}
      turnState={{ object_interaction_used: true }} onRefresh={onRefresh} />)
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    fireEvent.click(screen.getByRole('button', { name: '佩戴 圣徽' }))
    await waitFor(() => expect(charactersApi.changeHolySymbol).toHaveBeenCalledExactlyOnceWith('hero', {
      source: 'gear', item_index: 0, item_snapshot: symbol, placement: 'worn_visible',
      allow_action: true, combat_id: 'battle', expected_turn_token: '1:0:hero',
    }))
    await waitFor(() => expect(onRefresh).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false }))
  })
  it.each([['Arcane Focus', '奥术法器'], ['Holy Symbol', '圣徽'], ['Yew Wand', '紫杉魔杖'],
    ['Lute', '鲁特琴'], ['Musical Instrument', '乐器']])('draws %s using the original snapshot and remaining object interaction', async (name, label) => {
    const onRefresh = vi.fn().mockResolvedValue({})
    charactersApi.changeHeldItem.mockResolvedValue({ narration: '已拿出法器' })
    render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { gear: ['Rope', name] } } }}
      combat={{ combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'hero' }] }}
      turnState={{ object_interaction_used: true, action_used: false }} onRefresh={onRefresh} />)
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    expect(screen.getByText('免费交互已用完，本次整理需要一个动作。')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: `拿出 ${label}` }))
    await waitFor(() => expect(charactersApi.changeHeldItem).toHaveBeenCalledExactlyOnceWith('hero', {
      item_name: name, item_category: 'gear', item_index: 1, item_snapshot: name, held: true,
      allow_action: true, combat_id: 'battle', expected_turn_token: '1:0:hero',
    }))
    await waitFor(() => expect(onRefresh).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false }))
  })

  it('keeps focus controls disabled while a prior character command awaits recovery', () => {
    charactersApi.pendingCommand.mockReturnValue({ request_id: 'old' })
    render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { gear: ['Arcane Focus'] } } }} turnState={{}} />)
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    expect(screen.getByRole('button', { name: '拿出 奥术法器' })).toBeDisabled()
  })
  it('switches versatile grip after spending actions with the exact item and turn snapshot', async () => {
    const item = { name: 'Longsword', equipped: true, grip: 'one_handed', quantity: 1 }
    const player = { id: 'hero', equipment: { weapons: [item] }, derived: { weapon_grip_options: [{
      item_name: 'Longsword', item_index: 0, grip: 'one_handed', one_handed_dice: '1d8', two_handed_dice: '1d10',
    }] } }
    const onRefresh = vi.fn().mockResolvedValue({})
    charactersApi.changeWeaponGrip.mockResolvedValue({ narration: '改用双手攻击' })
    render(<CombatQuickInventory session={{ player }}
      combat={{ combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'hero' }] }}
      turnState={{ action_used: true, object_interaction_used: true }} onRefresh={onRefresh} />)
    const selector = screen.getByRole('combobox', { name: 'Longsword攻击持握方式' })
    expect(selector).not.toBeDisabled()
    fireEvent.change(selector, { target: { value: 'two_handed' } })
    await waitFor(() => expect(charactersApi.changeWeaponGrip).toHaveBeenCalledExactlyOnceWith('hero', {
      item_name: 'Longsword', item_index: 0, item_snapshot: item, grip: 'two_handed',
      combat_id: 'battle', expected_turn_token: '1:0:hero',
    }))
    await waitFor(() => expect(onRefresh).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false }))
  })

  it('blocks grip selection while an attack still awaits damage', () => {
    const item = { name: 'Longsword', equipped: true }
    render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { weapons: [item] },
      derived: { weapon_grip_options: [{ item_name: 'Longsword', item_index: 0, grip: 'one_handed',
        one_handed_dice: '1d8', two_handed_dice: '1d10' }] } } }}
      turnState={{ pending_attack: { used: false, hit: true } }} />)
    expect(screen.getByRole('combobox', { name: 'Longsword攻击持握方式' })).toBeDisabled()
  })

  it('offers visible ground items and binds pickup to the current actor and turn', async () => {
    const onRefresh = vi.fn().mockResolvedValue({})
    charactersApi.pickupGroundItem.mockResolvedValue({ narration: '拾起匕首' })
    const props = { session: { player: { id: 'hero', equipment: {} } }, onRefresh,
      combat: { combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'hero' }],
        entity_positions: { hero: { x: 1, y: 1 } }, ground_items: [
          { id: 'near', name: 'Dagger', position: { x: 2, y: 1 } },
          { id: 'far', name: 'Torch', position: { x: 4, y: 1 } }] }, turnState: { action_used: true } }
    render(<CombatQuickInventory {...props} />)
    expect(screen.getByRole('button', { name: '拾取 Torch（15尺 · 免费交互）' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '拾取 Dagger（5尺 · 免费交互）' }))
    await waitFor(() => expect(charactersApi.pickupGroundItem).toHaveBeenCalledExactlyOnceWith('hero', {
      ground_item_id: 'near', allow_action: false, combat_id: 'battle', expected_turn_token: '1:0:hero',
    }))
    await waitFor(() => expect(onRefresh).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false }))
  })
  it('draws after an attack using the free interaction and binds the displayed item snapshot', async () => {
    const item = { name: 'Dagger', equipped: false, quantity: 2 }
    const onRefresh = vi.fn().mockResolvedValue({})
    charactersApi.changeHeldItem.mockResolvedValue({ narration: '拿出匕首' })
    render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { weapons: [item] } } }}
      combat={{ combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'hero' }] }}
      turnState={{ action_used: true }} onRefresh={onRefresh} />)
    const button = screen.getByRole('button', { name: '拿出 Dagger（免费交互）' })
    expect(button).not.toBeDisabled()
    fireEvent.click(button)
    await waitFor(() => expect(charactersApi.changeHeldItem).toHaveBeenCalledExactlyOnceWith('hero', {
      item_name: 'Dagger', item_index: 0, item_category: 'weapon', item_snapshot: item,
      held: true, allow_action: false, combat_id: 'battle', expected_turn_token: '1:0:hero',
    }))
    await waitFor(() => expect(onRefresh).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false }))
  })

  it('labels a second interaction as an action and blocks it after the action is spent', async () => {
    const props = { session: { player: { id: 'hero', equipment: { weapons: [{ name: 'Dagger', equipped: true }] } } },
      combat: { combat_id: 'battle' }, turnState: { object_interaction_used: true }, onRefresh: vi.fn() }
    charactersApi.changeHeldItem.mockResolvedValue({})
    const view = render(<CombatQuickInventory {...props} />)
    fireEvent.click(screen.getByRole('button', { name: '收起 Dagger（动作）' }))
    await waitFor(() => expect(charactersApi.changeHeldItem).toHaveBeenCalledWith('hero', expect.objectContaining({ held: false, allow_action: true })))
    await waitFor(() => expect(props.onRefresh).toHaveBeenCalled())
    view.rerender(<CombatQuickInventory {...props} turnState={{ object_interaction_used: true, action_used: true }} />)
    expect(screen.getByRole('button', { name: '收起 Dagger（动作）' })).toBeDisabled()
  })
  it('stays hidden when the player has no consumables', () => {
    const { container } = render(
      <CombatQuickInventory
        session={{
          player: {
            id: 'char-1',
            equipment: {
              gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
            },
          },
        }}
      />,
    )

    expect(container).toBeEmptyDOMElement()
  })

  it('stays hidden when the player only has consumables without direct effects', () => {
    const { container } = render(
      <CombatQuickInventory
        session={{
          player: {
            id: 'char-1',
            equipment: {
              gear: [{ name: 'Torch', zh: '火把', consumable: true }],
            },
          },
        }}
      />,
    )

    expect(container).toBeEmptyDOMElement()
  })

  it('stacks duplicate consumables and applies the use result to the session', async () => {
    const onSessionChange = vi.fn()
    const onTurnStateChange = vi.fn()
    charactersApi.useItem.mockResolvedValue({
      item: 'Healing Potion',
      heal_amount: 6,
      hp_after: 10,
      equipment: {
        gear: [{ name: 'Healing Potion', zh: '治疗药水', consumable: true }],
      },
      turn_state: {
        action_used: true,
        bonus_action_used: false,
        reaction_used: false,
        movement_used: 0,
        movement_max: 6,
      },
    })

    render(
      <CombatQuickInventory
        session={{
          session_id: 'sess-1',
          player: {
            id: 'char-1',
            hp_current: 4,
            equipment: {
              gear: [
                { name: 'Healing Potion', zh: '治疗药水', consumable: true },
                { name: 'Healing Potion', zh: '治疗药水', consumable: true },
              ],
            },
          },
        }}
        onSessionChange={onSessionChange}
        onTurnStateChange={onTurnStateChange}
      />,
    )

    const panel = screen.getByRole('region', { name: '战斗快捷物品' })
    expect(panel).toHaveClass('combat-quick-inventory')
    expect(within(panel).getByText('快捷物品')).toHaveClass('combat-quick-inventory-title')
    const list = within(panel).getByRole('list', { name: '可用快捷物品' })
    expect(within(list).getByRole('listitem', { name: '快捷物品 治疗药水 x2' })).toBeInTheDocument()
    const button = within(list).getByRole('button', { name: '使用 治疗药水' })
    expect(button).toHaveClass('combat-quick-inventory-action')
    expect(button).toHaveTextContent('治疗药水 x2')

    fireEvent.click(button)

    await waitFor(() => {
      expect(charactersApi.useItem).toHaveBeenCalledWith('char-1', 'Healing Potion', {
        session_id: 'sess-1',
        use_in_combat: true,
      })
      expect(onSessionChange).toHaveBeenCalledWith(expect.objectContaining({
        player: expect.objectContaining({
          hp_current: 10,
          equipment: {
            gear: [{ name: 'Healing Potion', zh: '治疗药水', consumable: true }],
          },
        }),
      }))
      expect(onTurnStateChange).toHaveBeenCalledWith(expect.objectContaining({
        action_used: true,
      }))
    })
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('治疗药水 恢复 6 HP')
    })
  })

  it('merges added conditions from combat consumable results', async () => {
    const onSessionChange = vi.fn()
    charactersApi.useItem.mockResolvedValue({
      item: 'Potion of Fire Resistance',
      added_condition: 'fire_resistance',
      conditions: ['fire_resistance'],
      equipment: { gear: [] },
      turn_state: { action_used: true },
    })

    render(
      <CombatQuickInventory
        session={{
          session_id: 'sess-1',
          player: {
            id: 'char-1',
            conditions: [],
            equipment: {
              gear: [
                {
                  name: 'Potion of Fire Resistance',
                  zh: '火焰抗性药水',
                  consumable: true,
                  effect: 'fire_resistance',
                },
              ],
            },
          },
        }}
        onSessionChange={onSessionChange}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '使用 火焰抗性药水' }))

    await waitFor(() => {
      expect(onSessionChange).toHaveBeenCalledWith(expect.objectContaining({
        player: expect.objectContaining({
          conditions: ['fire_resistance'],
          equipment: { gear: [] },
        }),
      }))
    })
    expect(await screen.findByText('已使用 火焰抗性药水')).toBeInTheDocument()
  })

  it('uses a healer kit on a selected combat ally target', async () => {
    const onSessionChange = vi.fn()
    const onTurnStateChange = vi.fn()
    charactersApi.useItem.mockResolvedValue({
      item: "Healer's Kit",
      effect: 'stabilize',
      target_character_id: 'ally-1',
      target_name: '濒死队友',
      death_saves: { successes: 0, failures: 0, stable: true },
      equipment: {
        gear: [
          { name: "Healer's Kit", zh: '医疗包', consumable: true, uses: 9 },
        ],
      },
      turn_state: { action_used: true },
    })

    render(
      <CombatQuickInventory
        session={{
          session_id: 'sess-1',
          player: {
            id: 'char-1',
            name: '测试战士',
            hp_current: 8,
            equipment: {
              gear: [
                { name: "Healer's Kit", zh: '医疗包', consumable: true, uses: 10 },
              ],
            },
          },
          companions: [
            { id: 'ally-1', name: '濒死队友', hp_current: 0 },
          ],
        }}
        onSessionChange={onSessionChange}
        onTurnStateChange={onTurnStateChange}
      />,
    )

    const panel = screen.getByRole('region', { name: '战斗快捷物品' })
    const list = within(panel).getByRole('list', { name: '可用快捷物品' })
    expect(within(list).getByRole('listitem', { name: '快捷物品 医疗包 (10)' })).toBeInTheDocument()
    const targetSelect = within(list).getByRole('combobox', { name: '用于 医疗包' })
    expect(targetSelect).toHaveClass('combat-quick-inventory-select')
    fireEvent.change(targetSelect, { target: { value: 'ally-1' } })

    await waitFor(() => {
      expect(charactersApi.useItem).toHaveBeenCalledWith('char-1', "Healer's Kit", {
        session_id: 'sess-1',
        use_in_combat: true,
        target_character_id: 'ally-1',
      })
      expect(onSessionChange).toHaveBeenCalledWith(expect.objectContaining({
        player: expect.objectContaining({
          equipment: {
            gear: [
              { name: "Healer's Kit", zh: '医疗包', consumable: true, uses: 9 },
            ],
          },
        }),
        companions: [
          expect.objectContaining({
            id: 'ally-1',
            death_saves: { successes: 0, failures: 0, stable: true },
          }),
        ],
      }))
      expect(onTurnStateChange).toHaveBeenCalledWith(expect.objectContaining({
        action_used: true,
      }))
    })
    expect(await screen.findByText('已用 医疗包 稳定 濒死队友')).toBeInTheDocument()
  })

  it('disables consumables after the action has been used this turn', () => {
    render(
      <CombatQuickInventory
        session={{
          session_id: 'sess-1',
          player: {
            id: 'char-1',
            equipment: {
              gear: [
                { name: 'Healing Potion', zh: '治疗药水', consumable: true },
              ],
            },
          },
        }}
        turnState={{ action_used: true }}
      />,
    )

    expect(screen.getByRole('button', { name: '使用 治疗药水' })).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('本回合动作已使用')
  })

  it('disables consumables outside the player turn', () => {
    render(
      <CombatQuickInventory
        session={{
          session_id: 'sess-1',
          player: {
            id: 'char-1',
            equipment: {
              gear: [
                { name: 'Healing Potion', zh: '治疗药水', consumable: true },
              ],
            },
          },
        }}
        isPlayerTurn={false}
      />,
    )

    expect(screen.getByRole('button', { name: '使用 治疗药水' })).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('等待你的回合')
  })

  it('explains disabled consumables while combat is processing or syncing', () => {
    render(
      <CombatQuickInventory
        session={{
          session_id: 'sess-1',
          player: {
            id: 'char-1',
            equipment: {
              gear: [
                { name: 'Healing Potion', zh: '治疗药水', consumable: true },
              ],
            },
          },
        }}
        disabled
      />,
    )

    const button = screen.getByRole('button', { name: '使用 治疗药水' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', '正在结算或同步战斗')
    expect(screen.getByRole('status')).toHaveTextContent('正在结算或同步战斗')
  })
})


it('uses the controlled companion and refreshes combat without merging a historical receipt', async () => {
  const onRefresh = vi.fn().mockResolvedValue({ combat: { round_number: 2 } })
  const onSessionChange = vi.fn()
  const onTurnStateChange = vi.fn()
  charactersApi.useItem.mockResolvedValue({ hp_after: 20, turn_state: { action_used: true } })
  render(<CombatQuickInventory session={{ session_id: 's', player: { id: 'owner' }, companions: [] }}
    controlledCharacter={{ id: 'ally', equipment: { gear: [{ name: 'Healing Potion', consumable: true }] } }}
    combat={{ combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'ally' }] }}
    onRefresh={onRefresh} onSessionChange={onSessionChange} onTurnStateChange={onTurnStateChange} />)
  fireEvent.click(screen.getByRole('button', { name: /使用/ }))
  await waitFor(() => expect(onRefresh).toHaveBeenCalled())
  expect(charactersApi.useItem).toHaveBeenCalledWith('ally', 'Healing Potion', {
    session_id: 's', use_in_combat: true, combat_id: 'battle', expected_turn_token: '1:0:ally',
  })
  expect(onSessionChange).not.toHaveBeenCalled()
  expect(onTurnStateChange).not.toHaveBeenCalled()
})

it('can recover an earlier item result with an empty inventory outside the actor turn', async () => {
  charactersApi.pendingCommand.mockReturnValue('saved-command')
  charactersApi.recoverCommand.mockResolvedValue({ hp_after: 9 })
  const onRefresh = vi.fn().mockResolvedValue({ combat: null, combatEnded: true })
  const onError = vi.fn()
  render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { gear: [] } } }}
    isPlayerTurn={false} turnState={{ action_used: true }} onRefresh={onRefresh} onError={onError} />)
  fireEvent.click(screen.getByRole('button', { name: '确认角色操作结果' }))
  await waitFor(() => expect(onRefresh).toHaveBeenCalled())
  expect(charactersApi.recoverCommand).toHaveBeenCalledWith('hero')
  expect(onError).toHaveBeenCalledWith('')
  charactersApi.pendingCommand.mockReturnValue(null)
})

it('disables item use after the first attack of Extra Attack', () => {
  render(<CombatQuickInventory session={{ player: { id: 'hero', equipment: { gear: [{ name: 'Healing Potion', consumable: true }] } } }}
    turnState={{ action_used: false, attacks_made: 1 }} />)
  expect(screen.getByRole('button', { name: /使用/ })).toBeDisabled()
})
