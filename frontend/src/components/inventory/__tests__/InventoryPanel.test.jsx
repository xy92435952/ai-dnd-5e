import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { charactersApi } from '../../../api/client'
import InventoryPanel from '../InventoryPanel'

vi.mock('../../../api/client', () => ({
  charactersApi: {
    mageArmorOptions: vi.fn().mockResolvedValue({ can_cast: false, effects: [] }),
    mageArmor: vi.fn(),
    getShopInventory: vi.fn(),
    equipItem: vi.fn(),
    changeHeldItem: vi.fn(),
    changeHolySymbol: vi.fn(),
    useItem: vi.fn(),
    sellItem: vi.fn(),
    transferItem: vi.fn(),
    buyItem: vi.fn(),
    updateAmmo: vi.fn(),
    bindWeapon: vi.fn(),
  },
}))

describe('InventoryPanel', () => {
  it('mounts a symbol from the backpack and applies the returned character snapshot', async () => {
    const item = { name: 'Holy Symbol' }, shield = { name: 'Shield' }
    const changed = { id: 'hero', equipment: { gear: [], shield: { ...shield, holy_symbol: item } } }
    charactersApi.changeHolySymbol.mockResolvedValue({ character_snapshot: changed, narration: '已固定圣徽' })
    const onCharacterChange = vi.fn()
    render(<InventoryPanel character={{ id: 'hero', equipment: { gear: [item], shield } }} onCharacterChange={onCharacterChange} />)
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    fireEvent.click(screen.getByRole('button', { name: '固定圣徽到盾牌' }))
    await waitFor(() => expect(charactersApi.changeHolySymbol).toHaveBeenCalledExactlyOnceWith('hero', {
      source: 'gear', item_index: 0, item_snapshot: item, shield_snapshot: shield, placement: 'shield',
    }))
    await waitFor(() => expect(onCharacterChange).toHaveBeenCalledWith(changed))
  })
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows a saved ritual as waiting without claiming the weapon is bound', async () => {
    const character = { id: 'knight', derived: { subclass_effects: { weapon_bond: true } },
      class_resources: {}, equipment: { weapons: [{ name: 'Dagger' }] } }
    const snapshot = { ...character, pending_activity_command: { activity: { kind: 'weapon_bond', remaining_seconds: 3552 } } }
    const changed = vi.fn()
    charactersApi.bindWeapon.mockResolvedValue({ status: 'awaiting_spell_completion',
      narration: '绑定仪式进度已保存，请先结算同伴的施法，再继续原仪式。', character_snapshot: snapshot })
    const { rerender } = render(<InventoryPanel character={character} onCharacterChange={changed} />)
    fireEvent.click(screen.getByRole('button', { name: '进行仪式（1小时）' }))
    expect(await screen.findByText('绑定仪式进度已保存，请先结算同伴的施法，再继续原仪式。')).toBeInTheDocument()
    expect(screen.queryByText('武器绑定完成')).not.toBeInTheDocument()
    expect(changed).toHaveBeenCalledWith(snapshot)
    rerender(<InventoryPanel character={snapshot} onCharacterChange={changed} />)
    expect(screen.getByRole('button', { name: '进行仪式（1小时）' })).toBeDisabled()
  })

  it.each(['sell', 'transfer'])('keeps different material lots visible and targets the selected lot when using %s', async action => {
    charactersApi.sellItem.mockResolvedValue({ sell_price: 25, equipment: { gear: [] } })
    charactersApi.transferItem.mockResolvedValue({ target_character_id: 'ally', source_equipment: { gear: [] } })
    render(<InventoryPanel character={{ id: 'hero', equipment: { gear: ['Rope',
      { name: 'Diamond Dust', material_kind: 'diamond_dust', material_value_cp: 7500, quantity: 3 },
      { name: 'Diamond Dust', material_kind: 'diamond_dust', material_value_cp: 5000 }] } }}
      partyMembers={[{ id: 'ally', name: '同伴' }]} onCharacterChange={vi.fn()} />)
    const large = screen.getByText('材料价值 75 gp/份').closest('.inventory-row')
    expect(within(large).getByText('x3')).toBeInTheDocument()
    const small = screen.getByText('材料价值 50 gp/份').closest('.inventory-row')
    if (action === 'sell') {
      fireEvent.click(within(small).getByRole('button', { name: '出售' }))
      await waitFor(() => expect(charactersApi.sellItem).toHaveBeenCalledWith('hero', 'Diamond Dust', 'gear', 1))
    } else {
      fireEvent.change(within(small).getByRole('combobox', { name: '给予 Diamond Dust' }), { target: { value: 'ally' } })
      await waitFor(() => expect(charactersApi.transferItem).toHaveBeenCalledWith('hero', 'ally', 'Diamond Dust', 'gear', 1))
    }
  })

  it.each([['Arcane Focus', '奥术法器'], ['Holy Symbol', '圣徽'], ['Yew Wand', '紫杉魔杖'],
    ['Lute', '鲁特琴'], ['Musical Instrument', '乐器']])('draws %s by original inventory index and applies the saved result', async (name, label) => {
    charactersApi.changeHeldItem.mockResolvedValue({ equipment: { gear: ['Rope', { name, held: true }] }, narration: '已拿出法器' })
    const onCharacterChange = vi.fn()
    render(<InventoryPanel character={{ id: 'hero', equipment: { gear: ['Rope', name] } }} onCharacterChange={onCharacterChange} />)
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    fireEvent.click(screen.getByRole('button', { name: `拿出 ${label}` }))
    await waitFor(() => expect(charactersApi.changeHeldItem).toHaveBeenCalledExactlyOnceWith('hero', {
      item_name: name, item_category: 'gear', item_index: 1, item_snapshot: name, held: true,
    }))
    await waitFor(() => expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
      equipment: { gear: ['Rope', { name, held: true }] },
    })))
  })

  it('renders responsive inventory and shop layout hooks', async () => {
    charactersApi.getShopInventory.mockResolvedValue({
      pricing: {
        profile: 'market',
        label: 'Market pricing',
        buy_multiplier: 0.9,
        sell_rate: 0.55,
      },
      weapons: {},
      armor: {},
      gear: {
        Torch: { zh: 'Torch', cost: 1, description: 'Portable light for narrow corridors' },
      },
    })

    const { container } = render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: 'Tester',
          hp_current: 8,
          equipment: {
            gold: 10,
            weapons: [{ name: 'Longsword', zh: 'Longsword', damage: '1d8', equipped: true }],
            gear: [{ name: 'Rope', zh: 'Rope', cost: 1 }],
          },
        }}
        partyMembers={[{ id: 'ally-1', name: 'Ally' }]}
      />,
    )

    expect(container.querySelector('.inventory-panel')).toBeInTheDocument()
    expect(container.querySelector('.inventory-panel-header')).toBeInTheDocument()
    expect(container.querySelector('.inventory-section-title')).toHaveAttribute('data-compact', 'true')
    expect(container.querySelector('.inventory-shop-toggle')).toBeInTheDocument()
    expect(container.querySelector('.inventory-gold-strip')).toBeInTheDocument()
    expect(container.querySelector('.inventory-gold-icon')).toBeInTheDocument()
    expect(container.querySelector('.inventory-gold-value')).toHaveTextContent('10')
    expect(container.querySelector('.inventory-gold-unit')).toHaveTextContent('gp')
    expect(container.querySelectorAll('.inventory-section').length).toBeGreaterThanOrEqual(2)
    expect(container.querySelectorAll('.inventory-row').length).toBeGreaterThanOrEqual(2)
    expect(container.querySelector('.inventory-row-actions')).toBeInTheDocument()
    expect(container.querySelector('.inventory-row-action-button')).toBeInTheDocument()
    expect(container.querySelector('.inventory-row-select')).toBeInTheDocument()
    expect(container.querySelector('.inventory-item-meta')).toBeInTheDocument()
    expect(screen.getByText('1d8')).toHaveClass('inventory-item-meta-tone')
    expect(screen.getByText('1d8')).toHaveAttribute('data-tone', 'weapon')
    expect(screen.getByText('已装备')).toHaveClass('inventory-item-tag')
    expect(container.querySelector('.inventory-row[data-equipped="true"]')).toBeInTheDocument()

    fireEvent.click(container.querySelector('.inventory-shop-toggle'))

    await waitFor(() => {
      expect(charactersApi.getShopInventory).toHaveBeenCalledWith('char-1')
    })
    expect(container.querySelector('.inventory-shop-panel')).toBeInTheDocument()
    expect(container.querySelector('.inventory-shop-pricing.dynamic')).toBeInTheDocument()
    expect(container.querySelector('.inventory-shop-tabs')).toBeInTheDocument()
    expect(container.querySelector('.inventory-shop-grid')).toBeInTheDocument()
    expect(container.querySelector('.inventory-shop-card')).toBeInTheDocument()
    expect(container.querySelector('.inventory-shop-card-footer')).toBeInTheDocument()
    expect(container.querySelector('.inventory-shop-buy-button')).toBeInTheDocument()
  })

  it('equips weapons and merges returned equipment and derived stats', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.equipItem.mockResolvedValue({
      equipment: {
        gold: 10,
        weapons: [{ name: 'Longsword', zh: '长剑', damage: '1d8', equipped: true }],
      },
      derived: { ac: 16, attack_bonus: 5 },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          derived: { ac: 15 },
          equipment: {
            gold: 10,
            weapons: [{ name: 'Longsword', zh: '长剑', damage: '1d8', equipped: false }],
          },
        }}
        onCharacterChange={onCharacterChange}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '装备' }))

    await waitFor(() => {
      expect(charactersApi.equipItem).toHaveBeenCalledWith('char-1', 'Longsword', 'weapon', true)
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 10,
          weapons: [{ name: 'Longsword', zh: '长剑', damage: '1d8', equipped: true }],
        },
        derived: { ac: 16, attack_bonus: 5 },
      }))
    })
    expect(await screen.findByText('已装备 长剑')).toBeInTheDocument()
  })

  it('uses a consumable and updates hit points and remaining gear', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.useItem.mockResolvedValue({
      item: 'Healing Potion',
      heal_amount: 7,
      hp_after: 11,
      equipment: {
        gold: 10,
        gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 4,
          conditions: [],
          equipment: {
            gold: 10,
            gear: [
              { name: 'Healing Potion', zh: '治疗药水', consumable: true, cost: 50 },
              { name: 'Rope', zh: '绳索', cost: 1 },
            ],
          },
        }}
        onCharacterChange={onCharacterChange}
      />,
    )

    expect(screen.getByText('消耗品')).toHaveClass('inventory-item-tag')
    fireEvent.click(screen.getByRole('button', { name: '使用' }))

    await waitFor(() => {
      expect(charactersApi.useItem).toHaveBeenCalledWith('char-1', 'Healing Potion')
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        hp_current: 11,
        equipment: {
          gold: 10,
          gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
        },
      }))
    })
    expect(await screen.findByText('治疗药水 恢复 7 HP')).toBeInTheDocument()
  })

  it('merges an added condition after using a buff consumable', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.useItem.mockResolvedValue({
      item: 'Potion of Fire Resistance',
      added_condition: 'fire_resistance',
      conditions: ['fire_resistance'],
      equipment: {
        gold: 10,
        gear: [],
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          conditions: [],
          equipment: {
            gold: 10,
            gear: [
              {
                name: 'Potion of Fire Resistance',
                zh: '火焰抗性药水',
                consumable: true,
                effect: 'fire_resistance',
              },
            ],
          },
        }}
        onCharacterChange={onCharacterChange}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '使用' }))

    await waitFor(() => {
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        conditions: ['fire_resistance'],
        equipment: {
          gold: 10,
          gear: [],
        },
      }))
    })
    expect(await screen.findByText('已使用 火焰抗性药水')).toBeInTheDocument()
  })

  it('uses a healer kit on a selected party target and updates remaining uses', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.useItem.mockResolvedValue({
      item: "Healer's Kit",
      effect: 'stabilize',
      target_character_id: 'ally-1',
      target_name: '测试队友',
      death_saves: { successes: 0, failures: 0, stable: true },
      uses_remaining: 9,
      equipment: {
        gold: 10,
        gear: [
          {
            name: "Healer's Kit",
            zh: '医疗包',
            consumable: true,
            uses: 9,
          },
        ],
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          conditions: [],
          equipment: {
            gold: 10,
            gear: [
              {
                name: "Healer's Kit",
                zh: '医疗包',
                consumable: true,
                uses: 10,
              },
            ],
          },
        }}
        partyMembers={[{ id: 'ally-1', name: '测试队友' }]}
        onCharacterChange={onCharacterChange}
      />,
    )

    expect(screen.getByText('剩余 10 次')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('用于 医疗包'), { target: { value: 'ally-1' } })

    await waitFor(() => {
      expect(charactersApi.useItem).toHaveBeenCalledWith('char-1', "Healer's Kit", {
        target_character_id: 'ally-1',
      })
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 10,
          gear: [
            {
              name: "Healer's Kit",
              zh: '医疗包',
              consumable: true,
              uses: 9,
            },
          ],
        },
      }))
    })
    expect(await screen.findByText('已用 医疗包 稳定 测试队友')).toBeInTheDocument()
  })

  it('does not show a use action for consumables without implemented direct effects', () => {
    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 10,
            gear: [
              { name: 'Torch', zh: '火把', consumable: true, cost: 0.01 },
              { name: 'Rope', zh: '绳索', cost: 1 },
            ],
          },
        }}
      />,
    )

    expect(screen.getByText('火把')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '使用' })).not.toBeInTheDocument()
  })

  it('sells an unequipped item and updates gold and gear', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.sellItem.mockResolvedValue({
      sold: 'Rope',
      sell_price: 1,
      gold_remaining: 11,
      equipment: {
        gold: 11,
        gear: [],
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 10,
            gear: [{ name: 'Rope', zh: '绳索', cost: 2 }],
          },
        }}
        onCharacterChange={onCharacterChange}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '出售' }))

    await waitFor(() => {
      expect(charactersApi.sellItem).toHaveBeenCalledWith('char-1', 'Rope', 'gear', 0)
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 11,
          gear: [],
        },
      }))
    })
    expect(await screen.findByText('出售 绳索，获得 1 gp')).toBeInTheDocument()
  })

  it('updates the current character inventory after transferring an item', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.transferItem.mockResolvedValue({
      transferred: 'Healing Potion',
      target_character_id: 'ally-1',
      source_equipment: {
        gold: 10,
        gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
      },
      target_equipment: {
        gold: 0,
        gear: [{ name: 'Healing Potion', zh: '治疗药水', consumable: true }],
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          conditions: [],
          equipment: {
            gold: 10,
            gear: [
              { name: 'Healing Potion', zh: '治疗药水', consumable: true, cost: 50 },
              { name: 'Rope', zh: '绳索', cost: 1 },
            ],
          },
        }}
        partyMembers={[{ id: 'ally-1', name: '测试队友' }]}
        onCharacterChange={onCharacterChange}
      />,
    )

    fireEvent.change(screen.getByLabelText('给予 治疗药水'), { target: { value: 'ally-1' } })

    await waitFor(() => {
      expect(charactersApi.transferItem).toHaveBeenCalledWith(
        'char-1',
        'ally-1',
        'Healing Potion',
        'gear',
        0,
      )
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 10,
          gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
        },
      }))
    })
  })

  it('transfers shields with the shield category instead of armor', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.transferItem.mockResolvedValue({
      transferred: 'Shield',
      target_character_id: 'ally-1',
      source_equipment: {
        gold: 10,
        shield: null,
      },
      target_equipment: {
        gold: 0,
        shield: { name: 'Shield', zh: '盾牌', ac: 2, equipped: false },
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 10,
            shield: { name: 'Shield', zh: '盾牌', ac: 2, equipped: false },
          },
        }}
        partyMembers={[{ id: 'ally-1', name: '测试队友' }]}
        onCharacterChange={onCharacterChange}
      />,
    )

    expect(screen.getByText('AC 2')).toHaveClass('inventory-item-meta-tone')
    expect(screen.getByText('AC 2')).toHaveAttribute('data-tone', 'armor')
    fireEvent.change(screen.getByLabelText('给予 盾牌'), { target: { value: 'ally-1' } })

    await waitFor(() => {
      expect(charactersApi.transferItem).toHaveBeenCalledWith(
        'char-1',
        'ally-1',
        'Shield',
        'shield',
        0,
      )
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 10,
          shield: null,
        },
      }))
    })
  })

  it('opens the shop, buys an item, and merges the returned inventory', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.getShopInventory.mockResolvedValue({
      weapons: {},
      armor: {},
      gear: {
        Torch: { zh: '火把', cost: 1, description: '照明工具' },
      },
    })
    charactersApi.buyItem.mockResolvedValue({
      bought: 'Torch',
      quantity: 1,
      cost: 1,
      gold_remaining: 9,
      equipment: {
        gold: 9,
        gear: [{ name: 'Torch', zh: '火把', cost: 1, description: '照明工具' }],
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 10,
            gear: [],
          },
        }}
        onCharacterChange={onCharacterChange}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '打开商店' }))
    fireEvent.click(await screen.findByRole('button', { name: '购买' }))

    await waitFor(() => {
      expect(charactersApi.getShopInventory).toHaveBeenCalledWith('char-1')
      expect(charactersApi.buyItem).toHaveBeenCalledWith('char-1', 'Torch', 'gear', 1)
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 9,
          gear: [{ name: 'Torch', zh: '火把', cost: 1, description: '照明工具' }],
        },
      }))
    })
    expect(await screen.findByText('购买 火把')).toBeInTheDocument()
  })

  it('shows location shop pricing and modified item costs', async () => {
    charactersApi.getShopInventory.mockResolvedValue({
      pricing: {
        profile: 'market',
        label: '市集价格',
        buy_multiplier: 0.9,
        sell_rate: 0.55,
      },
      weapons: {},
      armor: {},
      gear: {
        'Healing Potion': { zh: '治疗药水', cost: 45, base_cost: 50, description: '恢复2d4+2 HP' },
      },
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 45,
            gear: [],
          },
        }}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '打开商店' }))

    expect(await screen.findByLabelText('Shop pricing')).toHaveTextContent('市集价格')
    expect(screen.getByLabelText('Shop pricing')).toHaveTextContent('买入 x0.9')
    expect(screen.getByLabelText('Shop pricing')).toHaveTextContent('卖出 55%')
    expect(screen.getByText('45 gp')).toHaveClass('inventory-shop-price-current')
    expect(screen.getByText('45 gp')).toHaveAttribute('data-affordable', 'true')
    expect(screen.getByText('原价 50 gp')).toHaveClass('inventory-shop-price-base')
  })

  it('adjusts ammunition without replacing the rest of the equipment', async () => {
    const onCharacterChange = vi.fn()
    charactersApi.updateAmmo.mockResolvedValue({
      weapon: 'Longbow',
      ammo: 19,
      change: -1,
    })

    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 10,
            weapons: [
              { name: 'Longbow', zh: '长弓', damage: '1d8', ammo: 20, equipped: false },
            ],
            gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
          },
        }}
        onCharacterChange={onCharacterChange}
      />,
    )

    expect(screen.getByRole('button', { name: '-1' })).toHaveClass('inventory-ammo-button')
    expect(screen.getByRole('button', { name: '+1' })).toHaveClass('inventory-ammo-button')
    fireEvent.click(screen.getByRole('button', { name: '-1' }))

    await waitFor(() => {
      expect(charactersApi.updateAmmo).toHaveBeenCalledWith('char-1', 'Longbow', -1)
      expect(onCharacterChange).toHaveBeenCalledWith(expect.objectContaining({
        equipment: {
          gold: 10,
          weapons: [
            { name: 'Longbow', zh: '长弓', damage: '1d8', ammo: 19, equipped: false },
          ],
          gear: [{ name: 'Rope', zh: '绳索', cost: 1 }],
        },
      }))
    })
    expect(await screen.findByText('长弓 弹药 19')).toBeInTheDocument()
  })

  it('renders stacked quantity tags with shared inventory item tag styling', () => {
    render(
      <InventoryPanel
        character={{
          id: 'char-1',
          name: '测试战士',
          hp_current: 8,
          equipment: {
            gold: 10,
            gear: [
              { name: 'Torch', zh: '火把', cost: 1 },
              { name: 'Torch', zh: '火把', cost: 1 },
              { name: 'Torch', zh: '火把', cost: 1 },
            ],
          },
        }}
      />,
    )

    expect(screen.getByText('x3')).toHaveClass('inventory-item-tag')
  })
})


it('does not apply a delayed inventory result to a different character', async () => {
  let finish
  charactersApi.useItem.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const onChange = vi.fn()
  const first = { id: 'first', equipment: { gear: [{ name: 'Healing Potion', consumable: true }] } }
  const view = render(<InventoryPanel character={first} onCharacterChange={onChange} />)
  fireEvent.click(screen.getByRole('button', { name: '使用' }))
  view.rerender(<InventoryPanel character={{ id: 'second', equipment: {} }} onCharacterChange={onChange} />)
  await act(async () => { finish({ character_snapshot: { ...first, hp_current: 10 } }) })
  expect(onChange).not.toHaveBeenCalled()
})
