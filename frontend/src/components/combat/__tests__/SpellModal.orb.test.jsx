import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import SpellModal from '../SpellModal'

const spell = { name: '繁彩球', name_en: 'Chromatic Orb', level: 1, type: 'damage', range: 18,
  damage_dice: '3d8', material_component: { spell_id: 'orb', label: '单颗价值至少50金币的钻石', cost_gp: 50, consumed: false } }
const combat = { entities: { p: { id: 'p', hp_current: 30, spell_material_status: { orb: null } },
  e: { id: 'e', name: '目标', hp_current: 30, is_enemy: true } },
  entity_positions: { p: { x: 1, y: 1 }, e: { x: 5, y: 1 } }, turn_states: { p: {} } }

it('requires one of six elements for ordinary and Ready and submits the same selected type', async () => {
  const cast = vi.fn(), ready = vi.fn()
  render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p" selectedTarget="e"
    combat={combat} slots={{ '1st': 2 }} onCast={cast} onReady={ready} onClose={vi.fn()} />)
  const picker = await screen.findByLabelText('繁彩球伤害类型')
  expect(picker).toHaveValue('')
  expect(picker.querySelectorAll('option')).toHaveLength(7)
  expect(screen.getByRole('button', { name: '施放【繁彩球】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '准备【繁彩球】' })).toBeDisabled()
  fireEvent.change(picker, { target: { value: 'poison' } })
  fireEvent.click(screen.getByRole('button', { name: '施放【繁彩球】' }))
  fireEvent.click(screen.getByRole('button', { name: '准备【繁彩球】' }))
  expect(cast).toHaveBeenCalledWith(spell, 1, { spell_damage_type: 'poison' })
  expect(ready).toHaveBeenCalledWith(spell, 1, 'e', { spell_damage_type: 'poison' })
  expect(screen.getByText(/准备时固定所选元素/)).toBeInTheDocument()
})

it('a chosen element cannot bypass the authoritative missing diamond reason', async () => {
  const state = { ...combat, entities: { ...combat.entities,
    p: { ...combat.entities.p, spell_material_status: { orb: '缺少单颗价值至少50金币的钻石' } } } }
  render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p" selectedTarget="e"
    combat={state} slots={{ '1st': 2 }} onCast={vi.fn()} onReady={vi.fn()} onClose={vi.fn()} />)
  fireEvent.change(await screen.findByLabelText('繁彩球伤害类型'), { target: { value: 'cold' } })
  expect(screen.getByRole('button', { name: '施放【繁彩球】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '准备【繁彩球】' })).toBeDisabled()
  expect(screen.getAllByText(/缺少单颗价值至少50金币的钻石/).length).toBeGreaterThan(0)
})

it('keeps the diamond mandatory with Subtle and sends the original element when the diamond is present', async () => {
  const audited = { ...spell, component_definition: { spell_id: 'orb', components: ['V', 'S', 'M'] } }
  const missing = '缺少单颗价值至少50金币的钻石'
  const caster = { ...combat.entities.p, char_class: 'Sorcerer', level: 3,
    class_resources: { sorcery_points: 2, metamagic_known: ['subtle', 'extended'] },
    spell_material_status: { orb: '此法术需要言语成分，沉默时无法施放。' },
    spell_subtle_material_status: { orb: missing } }
  const cast = vi.fn()
  const props = { spells: [audited], quickPick: spell.name, playerId: 'p', selectedTarget: 'e', slots: { '1st': 2 },
    onCast: cast, onReady: vi.fn(), onClose: vi.fn() }
  const { rerender } = render(<SpellModal {...props} combat={{ ...combat, entities: { ...combat.entities, p: caster } }} />)
  fireEvent.change(await screen.findByLabelText('繁彩球伤害类型'), { target: { value: 'cold' } })
  const button = screen.getByRole('button', { name: '施放【繁彩球】' })
  const readyButton = screen.getByRole('button', { name: '准备【繁彩球】' })
  expect(button).toBeDisabled()
  expect(readyButton).toBeDisabled()
  fireEvent.change(screen.getByRole('combobox', { name: '超魔选择' }), { target: { value: 'subtle' } })
  expect(button).toBeDisabled()
  expect(readyButton).toBeDisabled()
  expect(readyButton).toHaveAttribute('title', missing)
  expect(screen.getByLabelText('施法材料 繁彩球')).toHaveTextContent(missing)
  expect(screen.getByText('仍须提供材料，施法可能被察觉并遭到反制。')).toBeInTheDocument()
  expect(cast).not.toHaveBeenCalled()
  rerender(<SpellModal {...props} combat={{ ...combat, entities: { ...combat.entities,
    p: { ...caster, spell_subtle_material_status: { orb: null } } } }} />)
  expect(button).toBeEnabled()
  expect(screen.getByLabelText('施法材料 繁彩球')).toHaveTextContent('不消耗')
  expect(readyButton).toBeEnabled()
  fireEvent.click(button)
  expect(cast).toHaveBeenCalledExactlyOnceWith(audited, 1, { metamagic: 'subtle', spell_damage_type: 'cold' })
  fireEvent.click(readyButton)
  expect(props.onReady).toHaveBeenCalledExactlyOnceWith(audited, 1, 'e', { metamagic: 'subtle', spell_damage_type: 'cold' })
})
