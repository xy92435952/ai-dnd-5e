import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'
import savedUpcast from './fixtures/ice-storm-152/upcast-log-dice.json'

afterEach(cleanup)

const terrainEffect = {
  effect: 'ice_storm', cells: ['10_5', '10_6'], min_z: 0, max_z: 40,
  expires_on: 'caster_turn_end',
}

it('renders an empty Ready Ice Storm as terrain without a damage roll', () => {
  render(<CombatLogEntry log={{ role: 'player', dice_result: {
    type: 'ready_action', spell_name: '冰风暴', attack: null, damage: 0,
    aoe: [], target_results: [], dice: { target_results: [], terrain_effect: terrainEffect },
  } }} />)
  expect(screen.getByLabelText('战报效果')).toHaveTextContent('冰雹困难地形：2 格，高度 0–40 尺，持续至原施法者下回合结束')
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.queryByText('伤害 0')).not.toBeInTheDocument()
})

it('keeps the actual saving throw and zero damage when Ice Storm also hits a creature', () => {
  render(<CombatLogEntry log={{ role: 'player', dice_result: {
    spell_name: '冰风暴', damage: 0, dice: {
      terrain_effect: terrainEffect,
      target_results: [{ target_id: 'target', target_name: '守卫', damage: 0,
        save: { ability: 'dex', total: 18, dc: 16, success: true } }],
    },
  } }} />)
  const section = screen.getByLabelText('战报骰子')
  expect(section).toHaveTextContent('守卫：敏捷豁免 18 / DC 16')
  expect(section).toHaveTextContent('伤害 0')
  expect(section).toHaveTextContent('冰雹困难地形')
})

it('shows the original shared and upcast dice alongside damage actually resolved by type', () => {
  render(<CombatLogEntry log={{ role: 'player', dice_result: savedUpcast }} />)
  const section = screen.getByLabelText('战报骰子')
  expect(section).toHaveTextContent('原共享骰 · 钝击 2d8 (2 + 2) = 4')
  expect(section).toHaveTextContent('原共享骰 · 寒冷 4d6 (2 + 2 + 2 + 2) = 8')
  expect(section).toHaveTextContent('升环共享骰 · 钝击 1d8 (2) = 2')
  expect(section).toHaveTextContent('伤害 5（钝击 3，寒冷 2 · 抗性）')
  expect(section).toHaveTextContent('伤害 10（钝击 6，寒冷 4 · 抗性）')
})
